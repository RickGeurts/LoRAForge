"""Real LoRA fine-tuning via HuggingFace transformers + peft + bitsandbytes.

Heavy ML imports are deferred to function-call time so the FastAPI worker
doesn't pay the cost (and the GPU memory) at boot. Training is synchronous:
the POST /finetune request blocks until training finishes (a few minutes
after the first model download).

Pipeline
--------
1. Materialise (prompt, completion) pairs from labelled dataset rows.
2. Deterministic 90/10 train/val split.
3. QLoRA training on the train split with HF Trainer.
4. After each epoch, run greedy generation on the val split, parse the
   predicted label, and record real accuracy + F1.
5. Final adapter weights save to data/adapters/<adapter_id>/.
"""
from __future__ import annotations

import random
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from app.services import model_identity
from app.models.adapter import Adapter, EvaluationMetrics
from app.models.dataset import Dataset
from app.models.finetune import (
    FineTuneHyperparams,
    FineTuneMetrics,
    FineTuneRun,
    FineTuneStep,
    TrainingPair,
)
from app.models.run import TraceEntry
from app.models.task import Task
from app.services.task_contract import clean_labels, match_label

ProgressCallback = Callable[[dict], None]

ADAPTERS_ROOT = (
    Path(__file__).resolve().parent.parent.parent / "data" / "adapters"
)
_VAL_RATIO = 0.1
# Classifiers emit a label + short rationale; 24 tokens covers it.
# Generators (clause extractors) produce structured multi-line lists; the
# real prospectus extractor outputs ~25KB per document. We can't generate
# at full size during eval (would blow latency), so cap at ~512 tokens —
# enough to capture the first several clauses for ROUGE comparison.
_VAL_MAX_NEW_TOKENS_CLASSIFIER = 24
_VAL_MAX_NEW_TOKENS_GENERATOR = 512
# Training sequence budget, prompt + completion together. A classifier's
# completion is a label and a clause, so 512 is generous. A generator's
# is the structured output itself: at 512 the excerpt fills the window
# and the completion — the thing being learned — is truncated away, so
# the run trains on nothing and still reports a loss curve.
_MAX_LENGTH_CLASSIFIER = 512
# Headroom for the worst realistic case: a single clause that is itself a
# whole section (the Argenta programme has two over 4,000 characters),
# quoted in full on both sides of the pair.
_MAX_LENGTH_GENERATOR = 4_096
# Generators need more pairs to produce a meaningful split (the val set
# isn't a metric in itself; you need enough variation that ROUGE noise
# averages out). Refuse training below this.
_GENERATOR_MIN_PAIRS = 5
_SPLIT_SEED = 42

# Tasks from before label tables existed were binary eligibility
# classifiers; scoring falls back to that set only when a task has none.
_LEGACY_LABELS = ["eligible", "not_eligible"]
_LEGACY_ALIASES = {"not_eligible": ["not eligible", "not-eligible", "not"]}


def _scoring_task(task: Task | None) -> Task:
    """The label table evaluation scores against: the task's own, or the
    legacy eligible / not_eligible pair for a task without labels."""
    if task is not None and task.kind == "classifier" and clean_labels(task.labels):
        positive = task.positive_label
        if positive is None and clean_labels(task.labels) == _LEGACY_LABELS:
            positive = "eligible"  # what scoring always used for this pair
        return task.model_copy(update={"positive_label": positive})
    return Task.model_construct(
        id=task.id if task else "legacy",
        kind="classifier",
        labels=list(_LEGACY_LABELS),
        label_definitions={},
        label_aliases=dict(_LEGACY_ALIASES),
        positive_label="eligible",
        unmatched_answer="unknown",
    )


def _is_classifier_task(task: Task | None) -> bool:
    """Treat anything not explicitly a generator as classifier-shaped.

    Pre-existing data (some Tasks predate `kind`) is binary-classifier by
    construction; we only divert to generator handling when the task
    declares `kind="generator"` explicitly.
    """
    return task is None or task.kind != "generator"


def is_supported_base(base_model: str) -> bool:
    if "/" not in base_model:
        return False
    return base_model.lower().startswith("qwen/qwen2.5")


def _split_pairs(
    pairs: list[TrainingPair],
    task: Task | None = None,
) -> tuple[list[TrainingPair], list[TrainingPair]]:
    """Deterministic 90/10 split by shuffling with a fixed seed.

    For classifier tasks: stratified-ish — if val ends up with one class
    by chance, swap a pair in so eval is meaningful. For generator tasks
    that has no meaning (no labels), so we skip the rebalancing.
    """
    rnd = random.Random(_SPLIT_SEED)
    shuffled = list(pairs)
    rnd.shuffle(shuffled)

    val_size = max(1, int(len(shuffled) * _VAL_RATIO))
    val = shuffled[:val_size]
    train = shuffled[val_size:]

    if not _is_classifier_task(task):
        return train, val

    val_labels = {_extract_label(p.completion, task) for p in val}
    if len(val_labels) < 2 and len(pairs) >= 4:
        # Force at least one of each label into the val set.
        for p in train:
            label = _extract_label(p.completion, task)
            if label not in val_labels:
                val.append(p)
                train.remove(p)
                val_labels.add(label)
                break
    return train, val


def _extract_label(completion: str, task: Task | None = None) -> str:
    """The gold label of a 'label — rationale' completion."""
    scoring = _scoring_task(task)
    matched = match_label(scoring, completion)
    if matched is not None:
        return matched
    return completion.split("—", 1)[0].strip() or "unknown"


def _parse_predicted_label(response: str, task: Task | None = None) -> str:
    """The label a model's free-form answer gives, or 'unknown'."""
    return match_label(_scoring_task(task), response) or "unknown"


def _binary_metrics(
    predictions: list[str], golds: list[str], task: Task | None = None
) -> tuple[float, float]:
    """Accuracy, and F1 for the task's positive label (macro F1 over the
    task's labels when it names none)."""
    if not predictions:
        return 0.0, 0.0
    correct = sum(1 for p, g in zip(predictions, golds) if p == g)
    accuracy = correct / len(predictions)
    scoring = _scoring_task(task)
    if scoring.positive_label:
        return accuracy, _f1_for(scoring.positive_label, predictions, golds)
    labels = clean_labels(scoring.labels)
    scores = [_f1_for(label, predictions, golds) for label in labels]
    return accuracy, (sum(scores) / len(scores) if scores else 0.0)


def _f1_for(label: str, predictions: list[str], golds: list[str]) -> float:
    tp = sum(1 for p, g in zip(predictions, golds) if p == label and g == label)
    fp = sum(1 for p, g in zip(predictions, golds) if p == label and g != label)
    fn = sum(1 for p, g in zip(predictions, golds) if p != label and g == label)
    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    return (
        2 * precision * recall / (precision + recall)
        if (precision + recall) > 0
        else 0.0
    )


def _generator_rouge_metrics(
    predictions: list[str], golds: list[str]
) -> tuple[float, float, float]:
    """ROUGE-L precision / recall / F1 averaged across val pairs.

    Stemmed so paraphrasable inflections ("redeem"/"redeemed") don't
    penalise the model unfairly. ROUGE-L on the full prediction string
    is a coarse signal — paraphrase-tolerant but order-sensitive — but
    it gives a real numeric learning curve for clause extraction
    where exact-match is too strict.
    """
    if not predictions:
        return 0.0, 0.0, 0.0
    from rouge_score import rouge_scorer

    scorer = rouge_scorer.RougeScorer(["rougeL"], use_stemmer=True)
    p_total = r_total = f_total = 0.0
    n = 0
    for pred, gold in zip(predictions, golds):
        if not gold:
            # No reference text → no comparison possible; skip without
            # poisoning the average.
            continue
        score = scorer.score(gold, pred)["rougeL"]
        p_total += score.precision
        r_total += score.recall
        f_total += score.fmeasure
        n += 1
    if n == 0:
        return 0.0, 0.0, 0.0
    return p_total / n, r_total / n, f_total / n


def _format_eval_samples(
    val_pairs: list[TrainingPair],
    predictions: list[str],
    *,
    max_samples: int = 2,
    snippet_chars: int = 600,
) -> str:
    """Render a handful of (gold vs predicted) pairs for the audit notes.

    Generator metrics are not interpretable on their own — a 0.42 ROUGE-L
    could be "model is confused" or "model paraphrases heavily but the
    facts are right". Sample outputs let a human eyeball both interpretations.
    """
    chunks: list[str] = []
    for pair, pred in list(zip(val_pairs, predictions))[:max_samples]:
        gold = pair.completion or ""
        chunks.append(
            f"--- val sample (rowId={pair.row_id or '?'}) ---\n"
            f"GOLD ({len(gold):,} chars):\n{gold[:snippet_chars]}"
            + (" …" if len(gold) > snippet_chars else "")
            + f"\n\nPREDICTED ({len(pred):,} chars):\n{pred[:snippet_chars]}"
            + (" …" if len(pred) > snippet_chars else "")
        )
    return "\n\n".join(chunks)


def execute_real_finetune(
    *,
    dataset: Dataset,
    base_model: str,
    adapter_name: str,
    hyperparams: FineTuneHyperparams,
    task: Task | None = None,
    started_at: datetime | None = None,
    on_progress: ProgressCallback | None = None,
    splits: dict[str, str] | None = None,
) -> tuple[FineTuneRun, Adapter]:
    started = started_at or datetime.now(timezone.utc)

    from app.services.finetune_executor import (
        check_materialisation_quality,
        materialise,
    )

    mat = materialise(dataset, task)
    check_materialisation_quality(mat)
    pairs = mat.pairs
    if not pairs:
        raise ValueError(
            "Real training requires at least one labelled row and a task "
            "with a non-empty prompt template. None were materialised."
        )

    is_classifier = _is_classifier_task(task)
    if not is_classifier and len(pairs) < _GENERATOR_MIN_PAIRS:
        raise ValueError(
            f"Generator-task fine-tuning needs at least {_GENERATOR_MIN_PAIRS} "
            f"materialised pairs to produce a meaningful train/val split — "
            f"got {len(pairs)}. Label more documents in LabelLex (or add more "
            "rows to the dataset) and re-publish."
        )

    test_pairs: list[TrainingPair] = []
    if splits is not None:
        # The dataset version fixed the split per row, before any document
        # was cut into windows, so every window of a document sits on the
        # same side. Test rows are held back and scored once at the end.
        from app.services.dataset_versions import split_of

        train_pairs, val_pairs = [], []
        for p in pairs:
            part = split_of(p.row_id, splits)
            if part == "test":
                test_pairs.append(p)
            elif part == "validation":
                val_pairs.append(p)
            else:
                train_pairs.append(p)
    else:
        train_pairs, val_pairs = _split_pairs(pairs, task)
    if not val_pairs:
        raise ValueError(
            "Dataset too small to split off a validation set. Add more rows."
        )

    val_max_new_tokens = (
        _VAL_MAX_NEW_TOKENS_CLASSIFIER
        if is_classifier
        else _VAL_MAX_NEW_TOKENS_GENERATOR
    )

    adapter_id = f"adp_{uuid.uuid4().hex[:10]}"
    adapter_path = ADAPTERS_ROOT / adapter_id
    adapter_path.mkdir(parents=True, exist_ok=True)

    trace: list[TraceEntry] = []
    cursor = started

    def _emit(
        stage_id: str,
        label: str,
        summary: str,
        ms: int = 60,
        status: str = "ok",
    ) -> None:
        nonlocal cursor
        node_started = cursor
        cursor = cursor + timedelta(milliseconds=ms)
        trace.append(
            TraceEntry(
                nodeId=stage_id,
                nodeType=stage_id,
                label=label,
                group="finetune",
                status=status,  # type: ignore[arg-type]
                summary=summary,
                startedAt=node_started,
                finishedAt=cursor,
            )
        )

    import torch
    from datasets import Dataset as HFDataset
    from peft import (
        LoraConfig,
        get_peft_model,
        prepare_model_for_kbit_training,
    )
    from transformers import (
        AutoModelForCausalLM,
        AutoTokenizer,
        BitsAndBytesConfig,
        DataCollatorForLanguageModeling,
        Trainer,
        TrainerCallback,
        TrainingArguments,
    )

    if not torch.cuda.is_available():
        raise RuntimeError("Real training requires a CUDA GPU.")

    _emit(
        "stage_dataset",
        "Dataset",
        f"Loaded {dataset.row_count} examples from '{dataset.name}'.",
    )
    skipped_note = ""
    if mat.skipped:
        skipped_note = f" Skipped {mat.skipped} row(s): {mat.summary()}."
    if is_classifier:
        val_label_counts: dict[str, int] = {}
        for p in val_pairs:
            label = _extract_label(p.completion, task)
            val_label_counts[label] = val_label_counts.get(label, 0) + 1
        pair_note = "val labels = " + ", ".join(
            f"{n} {label}" for label, n in sorted(val_label_counts.items())
        ) + "."
    else:
        avg_completion_chars = (
            sum(len(p.completion) for p in val_pairs) // max(1, len(val_pairs))
        )
        pair_note = (
            f"generator task ({task.id if task else '?'}); "
            f"avg val completion length ≈ {avg_completion_chars:,} chars."
        )
    _emit(
        "stage_pairs",
        "Materialise prompts",
        f"Built {len(pairs)} pairs; train/val split {len(train_pairs)}/"
        f"{len(val_pairs)}"
        + (f" (+{len(test_pairs)} held-back test)" if test_pairs else "")
        + (" from the dataset version's split" if splits is not None else "")
        + f"; {pair_note}" + skipped_note,
    )

    tokenizer = AutoTokenizer.from_pretrained(base_model)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token

    bnb_config = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_compute_dtype=torch.bfloat16,
        bnb_4bit_use_double_quant=True,
    )

    model = AutoModelForCausalLM.from_pretrained(
        base_model,
        quantization_config=bnb_config,
        device_map="auto",
        torch_dtype=torch.bfloat16,
    )
    model = prepare_model_for_kbit_training(model)

    lora_config = LoraConfig(
        r=8,
        lora_alpha=16,
        lora_dropout=0.1,
        target_modules=[
            "q_proj",
            "k_proj",
            "v_proj",
            "o_proj",
            "gate_proj",
            "up_proj",
            "down_proj",
        ],
        bias="none",
        task_type="CAUSAL_LM",
    )
    model = get_peft_model(model, lora_config)
    trainable, total = _count_trainable(model)

    _emit(
        "stage_base_model",
        "Base Model",
        f"Loaded {base_model} on {torch.cuda.get_device_name(0)} with 4-bit "
        f"NF4 quantisation. Trainable LoRA params: {trainable:,} / {total:,} "
        f"({100 * trainable / total:.2f}%).",
    )

    # Format training set with full assistant turn (loss target).
    def _format_train(pair: TrainingPair) -> str:
        messages = [
            {"role": "user", "content": pair.prompt},
            {"role": "assistant", "content": pair.completion},
        ]
        return tokenizer.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=False
        )

    formatted = [{"text": _format_train(p)} for p in train_pairs]
    hf_train_ds = HFDataset.from_list(formatted)

    max_length = (
        _MAX_LENGTH_CLASSIFIER if is_classifier else _MAX_LENGTH_GENERATOR
    )
    # Truncation silently removes the end of a sequence — which, in a
    # (prompt, completion) pair, is the completion. Count what doesn't fit
    # and say so in the trace: a run that learned from half its labels
    # must not look identical to one that learned from all of them.
    over_budget = sum(
        1
        for item in formatted
        if len(tokenizer(item["text"])["input_ids"]) > max_length
    )
    if over_budget:
        _emit(
            "stage_tokenise",
            "Tokenise",
            f"{over_budget}/{len(formatted)} training pairs exceed the "
            f"{max_length}-token budget and will be truncated — their "
            "completions are cut short. Shorten the dataset's excerpts or "
            "raise the budget before trusting these metrics.",
            status="warn",
        )

    def _tokenize(batch):
        out = tokenizer(
            batch["text"],
            padding="max_length",
            truncation=True,
            max_length=max_length,
        )
        out["labels"] = [list(ids) for ids in out["input_ids"]]
        return out

    tokenized_train = hf_train_ds.map(
        _tokenize, batched=True, remove_columns=["text"]
    )

    # Per-epoch training-loss + per-epoch validation-eval state.
    losses: list[float] = []
    history: list[FineTuneStep] = []
    # Last per-epoch raw model outputs, kept so the final adapter notes
    # can include sample (gold vs predicted) snippets for human review —
    # essential for generator tasks where a single ROUGE number isn't
    # interpretable on its own.
    last_predictions: list[str] = []

    def _evaluate_on_val(eval_pairs: list[TrainingPair] | None = None) -> tuple[float, float, float]:
        """Run greedy generation against the val pairs and compute metrics.

        Classifier tasks: parse the predicted label, return binary
        (accuracy, f1, 0.0). Generator tasks: return ROUGE-L
        (recall, f1, 0.0) so the existing FineTuneStep schema stays
        unchanged — the metrics pane is task-aware via the notes field.
        Eval loss is reported as 0 in both cases; train loss is logged
        alongside via the callback.
        """
        nonlocal last_predictions
        scored = val_pairs if eval_pairs is None else eval_pairs
        model.eval()
        raw_responses: list[str] = []
        for pair in scored:
            messages = [
                {"role": "user", "content": pair.prompt},
            ]
            chat_text = tokenizer.apply_chat_template(
                messages, tokenize=False, add_generation_prompt=True
            )
            inputs = tokenizer(chat_text, return_tensors="pt").to(model.device)
            with torch.no_grad():
                output = model.generate(
                    **inputs,
                    max_new_tokens=val_max_new_tokens,
                    do_sample=False,
                    pad_token_id=tokenizer.pad_token_id,
                )
            prompt_len = inputs["input_ids"].shape[-1]
            new_tokens = output[0, prompt_len:]
            response = tokenizer.decode(new_tokens, skip_special_tokens=True)
            raw_responses.append(response)
        model.train()
        if eval_pairs is None:
            last_predictions = raw_responses

        if is_classifier:
            preds = [_parse_predicted_label(r, task) for r in raw_responses]
            golds = [_extract_label(p.completion, task) for p in scored]
            accuracy, f1 = _binary_metrics(preds, golds, task)
            return accuracy, f1, 0.0

        golds = [p.completion for p in scored]
        _, recall, f1 = _generator_rouge_metrics(raw_responses, golds)
        return recall, f1, 0.0

    # Compute total expected steps so the progress fraction is meaningful
    # before the trainer starts emitting state.global_step.
    grad_accum = max(1, hyperparams.batch_size)
    expected_steps_per_epoch = max(1, len(train_pairs) // grad_accum)
    total_steps_estimate = expected_steps_per_epoch * hyperparams.epochs

    if on_progress:
        on_progress(
            {
                "total_steps": total_steps_estimate,
                "current_step": 0,
                "current_epoch": 0,
                "progress": 0.0,
            }
        )

    class _LossCallback(TrainerCallback):
        def on_log(self, args, state, control, logs=None, **kwargs):
            if logs and "loss" in logs:
                losses.append(float(logs["loss"]))

    class _ProgressCallback(TrainerCallback):
        """Report (current_step, total_steps, current_epoch, progress) to the
        caller after every optimiser step so the UI can show a live bar.
        """

        def on_step_end(self, args, state, control, **kwargs):
            if on_progress is None:
                return
            total = state.max_steps or total_steps_estimate
            step = state.global_step or 0
            epoch = int(state.epoch or 0) + 1
            progress = step / total if total > 0 else 0.0
            on_progress(
                {
                    "total_steps": total,
                    "current_step": step,
                    "current_epoch": min(epoch, hyperparams.epochs),
                    "progress": min(1.0, progress),
                }
            )

    class _PerEpochEvalCallback(TrainerCallback):
        def on_epoch_end(self, args, state, control, **kwargs):
            epoch = int(round(state.epoch or 0))
            # state.epoch may be float (e.g. 1.0). Map to 1-based int.
            if epoch < 1:
                epoch = max(1, len(history) + 1)
            # Recent epoch's training loss = mean of new losses since last entry.
            already_consumed = sum(1 for _ in history)
            steps_per_epoch = max(1, len(losses) // max(1, hyperparams.epochs))
            chunk_start = already_consumed * steps_per_epoch
            chunk = losses[chunk_start:] or losses[-1:]
            avg_loss = sum(chunk) / len(chunk) if chunk else 0.0

            accuracy, f1, _ = _evaluate_on_val()
            history.append(
                FineTuneStep(
                    epoch=epoch,
                    accuracy=round(accuracy, 4),
                    f1=round(f1, 4),
                    evalLoss=round(avg_loss, 4),
                )
            )
            metric_label = (
                f"accuracy={accuracy:.3f}, f1={f1:.3f}"
                if is_classifier
                else f"rougeL_recall={accuracy:.3f}, rougeL_f1={f1:.3f}"
            )
            _emit(
                f"stage_epoch_{epoch}",
                f"Epoch {epoch} eval",
                f"Validation on {len(val_pairs)} examples: "
                f"{metric_label}, train_loss={avg_loss:.4f}.",
                ms=int(val_max_new_tokens * len(val_pairs) * 30),
            )

    args = TrainingArguments(
        output_dir=str(adapter_path / "training_artifacts"),
        num_train_epochs=hyperparams.epochs,
        per_device_train_batch_size=1,
        gradient_accumulation_steps=max(1, hyperparams.batch_size),
        learning_rate=hyperparams.learning_rate,
        bf16=True,
        logging_steps=1,
        save_strategy="no",
        report_to=[],
        optim="paged_adamw_8bit",
        warmup_ratio=0.03,
        weight_decay=0.01,
        max_grad_norm=1.0,
        disable_tqdm=True,
    )

    data_collator = DataCollatorForLanguageModeling(
        tokenizer=tokenizer, mlm=False
    )

    trainer = Trainer(
        model=model,
        args=args,
        train_dataset=tokenized_train,
        data_collator=data_collator,
        callbacks=[_LossCallback(), _PerEpochEvalCallback(), _ProgressCallback()],
    )

    _emit(
        "stage_trainer_start",
        "LoRA Trainer",
        f"Starting QLoRA training: {hyperparams.epochs} epochs, "
        f"effective batch={hyperparams.batch_size}, "
        f"lr={hyperparams.learning_rate}, optim=paged_adamw_8bit.",
    )

    train_start = time.monotonic()
    train_result = trainer.train()
    train_seconds = time.monotonic() - train_start
    final_loss = float(train_result.training_loss)

    model.save_pretrained(str(adapter_path))
    tokenizer.save_pretrained(str(adapter_path))

    _emit(
        "stage_save",
        "Save adapter",
        f"Saved LoRA weights and tokenizer to data/adapters/{adapter_id}/. "
        f"Final training loss: {final_loss:.4f}. Wall-clock: {train_seconds:.1f}s.",
    )

    test_accuracy: float | None = None
    test_f1: float | None = None
    if test_pairs:
        test_accuracy, test_f1, _ = _evaluate_on_val(test_pairs)
        _emit(
            "stage_test",
            "Test set",
            f"Scored once on {len(test_pairs)} held-back test example(s): "
            f"{'accuracy' if is_classifier else 'ROUGE-L recall'} {test_accuracy:.3f}, "
            f"f1 {test_f1:.3f}.",
        )

    final_step = history[-1] if history else None
    final_accuracy = final_step.accuracy if final_step else 0.0
    final_f1 = final_step.f1 if final_step else 0.0

    if is_classifier:
        notes = (
            f"Real QLoRA training on {torch.cuda.get_device_name(0)}. "
            f"accuracy/f1 measured on a {len(val_pairs)}-example held-out "
            "split via greedy generation."
        )
        eval_summary = (
            f"Final val accuracy {final_accuracy:.3f}, f1 {final_f1:.3f}"
        )
    else:
        sample_block = _format_eval_samples(val_pairs, last_predictions)
        notes = (
            f"Real QLoRA training on {torch.cuda.get_device_name(0)} "
            f"(generator task). accuracy field = ROUGE-L recall, f1 field = "
            f"ROUGE-L F1, both averaged over {len(val_pairs)} held-out "
            f"examples via greedy generation (max {val_max_new_tokens} "
            "new tokens per pair).\n\n"
            "ROUGE-L is paraphrase-tolerant but order-sensitive; treat the "
            "headline number as a learning-curve signal, not a quality "
            "verdict. Sample (gold vs predicted) outputs from the final "
            "epoch are shown below.\n\n"
            f"{sample_block}"
        )
        eval_summary = (
            f"Final val ROUGE-L recall {final_accuracy:.3f}, "
            f"f1 {final_f1:.3f}"
        )

    metrics = FineTuneMetrics(
        accuracy=round(final_accuracy, 4),
        f1=round(final_f1, 4),
        evalLoss=round(final_loss, 4),
        testAccuracy=round(test_accuracy, 4) if test_accuracy is not None else None,
        testF1=round(test_f1, 4) if test_f1 is not None else None,
        testSize=len(test_pairs) or None,
        notes=notes,
        history=history,
    )

    _emit(
        "stage_evaluation",
        "Final Evaluation",
        f"{eval_summary} on {len(val_pairs)} held-out examples "
        f"(final train loss {final_loss:.4f}).",
    )

    relative_weights = f"data/adapters/{adapter_id}"
    adapter = Adapter(
        id=adapter_id,
        name=adapter_name,
        baseModel=base_model,
        taskType=dataset.task_type,
        version="0.1.0",
        status="trained",
        trainingDataSummary=(
            f"{len(train_pairs)} train + {len(val_pairs)} val examples from "
            f"'{dataset.name}' (real QLoRA on {base_model})."
        ),
        evaluationMetrics=EvaluationMetrics(
            accuracy=round(final_accuracy, 4),
            f1=round(final_f1, 4),
            notes=(
                f"Held-out val accuracy {final_accuracy:.3f}, f1 {final_f1:.3f}; "
                + (
                    f"held-back test ({len(test_pairs)}) {test_accuracy:.3f} / "
                    f"f1 {test_f1:.3f}; "
                    if test_accuracy is not None and test_f1 is not None
                    else ""
                )
                + f"final training loss {final_loss:.4f}."
            ),
        ),
        weightsPath=relative_weights,
        # Pin the weights as written: a run refuses this adapter if the
        # files on disk no longer match.
        weightsSha256=model_identity.weights_sha256(relative_weights),
        createdAt=cursor,
    )

    run = FineTuneRun(
        id=f"ft_{uuid.uuid4().hex[:12]}",
        datasetId=dataset.id,
        baseModel=base_model,
        adapterName=adapter_name,
        taskType=dataset.task_type,
        hyperparams=hyperparams,
        status="completed",
        metrics=metrics,
        producedAdapterId=adapter_id,
        trace=trace,
        trainingPairs=pairs,
        startedAt=started,
        finishedAt=cursor,
    )

    del trainer, model, tokenizer
    import gc

    gc.collect()
    torch.cuda.empty_cache()

    return run, adapter


def _count_trainable(model) -> tuple[int, int]:
    trainable = 0
    total = 0
    for param in model.parameters():
        n = param.numel()
        total += n
        if param.requires_grad:
            trainable += n
    return trainable, total
