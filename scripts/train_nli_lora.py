"""
Trains a LoRA adapter on the NLI judge's model (scripts/nli_judge.py) from evals/training/nli-checks.jsonl
(scripts/build_nli_checks.py), and saves the merged model where nli_judge.makeModel and
scripts/calibrate_judges.py --nli-model can load it by path. Local only: no API calls.

The adapter is picked by what the judge is for, not by sentence accuracy: after each epoch every dev pair of
evals/training/pairs.jsonl is judged with nliRewrite, and the epoch with the best catch rate minus false-alarm rate
is kept (epoch 0, the base model, is the bar to beat).

Labels: entailment and contradiction train on their own class; not-entailment on P(neutral) + P(contradiction), since
the judge fails a check on low entailment either way. Entailment rows outnumber the rest about 6 to 1, so each label
is weighted by its inverse frequency (sqrt of it by default, so the entailment rows that fix false alarms still count).

Usage:
python3 scripts/train_nli_lora.py --limit 64 --epochs 1   # smoke test: a few steps, no save unless --out
python3 scripts/train_nli_lora.py                         # train and save to models/nli-lora/<date>/
python3 scripts/calibrate_judges.py --add-nli <label> --nli-model models/nli-lora/<date>
"""
import argparse
import json
import math
import random
import sys
import time
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from scripts.build_nli_checks import CONTRADICTION, ENTAILMENT, NOT_ENTAILMENT, loadPairs  # noqa: E402
from scripts.build_nli_checks import OUTPUT as CHECKS  # noqa: E402
from scripts.nli_judge import NLI_DEFAULT_MODEL, NliError, NliModel, nliRewrite  # noqa: E402

MODELS_DIR = REPO / "models" / "nli-lora"
#Which of the model's classes each label accepts
ACCEPTS = {ENTAILMENT: ("entailment",), CONTRADICTION: ("contradiction",), NOT_ENTAILMENT: ("neutral", "contradiction")}
#DeBERTa-v2/v3's attention projections; the classifier and pooler are trained in full
TARGET_MODULES = ["query_proj", "key_proj", "value_proj"]
SAVED_MODULES = ["classifier", "pooler"]
MAX_LENGTH = 512
SEED = 20261123


def loadRows(path: Path = CHECKS) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def labelWeights(rows: list[dict], how: str) -> dict[str, float]:
    """
    * @brief Each label's loss weight: 1 for all ("none"), or its inverse frequency ("inverse") or the square root of
    *    it ("sqrt"), scaled so the average row weighs 1.
    """
    counts = {label: sum(row["label"] == label for row in rows) for label in ACCEPTS}
    if how == "none":
        return {label: 1.0 for label in ACCEPTS}
    raw = {label: (len(rows) / count) ** (0.5 if how == "sqrt" else 1.0) if count else 0.0
           for label, count in counts.items()}
    mean = sum(raw[row["label"]] for row in rows) / len(rows)
    return {label: weight / mean for label, weight in raw.items()}


def judgePairs(pairs: list[dict], model: NliModel) -> dict:
    """
    * @brief The judge's verdicts on pairs: {catchRate, falseAlarmRate, score (catch minus false alarms), errors}.
    """
    caught = falseAlarms = bad = good = errors = 0
    for pair in pairs:
        try:
            passed = nliRewrite(pair["prompt"], pair["rewrite"], model).passed
        except NliError:
            errors += 1
            continue
        if pair["label"] == "bad":
            bad += 1
            caught += not passed
        else:
            good += 1
            falseAlarms += not passed
    catchRate = caught / bad if bad else 0.0
    falseAlarmRate = falseAlarms / good if good else 0.0
    return {"catchRate": round(catchRate, 3), "falseAlarmRate": round(falseAlarmRate, 3),
            "score": round(catchRate - falseAlarmRate, 3), "errors": errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", default=NLI_DEFAULT_MODEL, help=f"3-way NLI model to adapt (default: {NLI_DEFAULT_MODEL})")
    parser.add_argument("--out", help="where to save the merged model (default: models/nli-lora/<today>; "
                                      "a --limit run saves only with --out)")
    parser.add_argument("--epochs", type=int, default=4)
    parser.add_argument("--rank", type=int, default=16)
    parser.add_argument("--lr", type=float, default=2e-4)
    parser.add_argument("--batch", type=int, default=8)
    parser.add_argument("--accumulate", type=int, default=2)
    parser.add_argument("--weights", choices=("sqrt", "inverse", "none"), default="sqrt")
    parser.add_argument("--limit", type=int, help="train on this many rows and judge 40 dev pairs (smoke test)")
    parser.add_argument("--device", default=None, help="torch device (default: mps when available, else cpu)")
    args = parser.parse_args()

    try:
        import torch
        from peft import LoraConfig, get_peft_model
        from transformers import AutoModelForSequenceClassification, AutoTokenizer, get_linear_schedule_with_warmup
    except ImportError as error:
        sys.exit(f"Training needs torch, transformers and peft: pip install -r requirements-train.txt ({error})")

    random.seed(SEED)
    torch.manual_seed(SEED)
    device = torch.device(args.device or ("mps" if torch.backends.mps.is_available() else "cpu"))
    tokenizer = AutoTokenizer.from_pretrained(args.base)
    #fp32: the checkpoint is saved in fp16, which transformers keeps by default, and AdamW's eps (1e-8) is 0 in
    #fp16, so the first step turns the trained-in-full classifier to NaN
    model = AutoModelForSequenceClassification.from_pretrained(args.base, dtype=torch.float32)
    classes = {label.lower(): int(index) for index, label in model.config.id2label.items()}
    if set(classes) != {"entailment", "neutral", "contradiction"}:
        sys.exit(f"{args.base} isn't a 3-way NLI model (its labels are {sorted(classes)})")
    maxLength = min(tokenizer.model_max_length, MAX_LENGTH)

    rows = loadRows()
    train = [row for row in rows if row["split"] == "train"]
    tooLong = [row for row in train if len(tokenizer(row["premise"], row["hypothesis"])["input_ids"]) > maxLength]
    train = [row for row in train if row not in tooLong]
    random.shuffle(train)
    if args.limit:
        train = train[:args.limit]
    devPairs = [pair for pair in loadPairs() if pair["split"] == "dev"]
    if args.limit:
        devPairs = random.Random(SEED).sample(devPairs, min(40, len(devPairs)))
    weights = labelWeights(train, args.weights)
    print(f"{len(train)} train rows ({len(tooLong)} too long, left out), {len(devPairs)} dev pairs, device {device}")
    print("label weights: " + ", ".join(f"{label} {weight:.2f}" for label, weight in weights.items()))

    model = get_peft_model(model, LoraConfig(task_type="SEQ_CLS", r=args.rank, lora_alpha=2 * args.rank,
                                             lora_dropout=0.1, target_modules=TARGET_MODULES,
                                             modules_to_save=SAVED_MODULES))
    model.print_trainable_parameters()
    model.to(device)

    def predict(pairs):
        scores = []
        model.eval()
        with torch.no_grad():
            for start in range(0, len(pairs), 16):
                chunk = pairs[start:start + 16]
                for premise, hypothesis in chunk:
                    length = len(tokenizer(premise, hypothesis)["input_ids"])
                    if length > maxLength:
                        raise NliError(f"Too long: {length} tokens (it reads {maxLength})")
                batch = tokenizer([p for p, _ in chunk], [h for _, h in chunk], padding=True, return_tensors="pt")
                probs = torch.softmax(model(**batch.to(device)).logits.float(), dim=-1).cpu()
                scores += [{label: float(row[index]) for label, index in classes.items()} for row in probs]
        return scores
    judged = NliModel(f"{args.base}+lora", predict)

    def evaluate(epoch: int) -> dict:
        started = time.time()
        result = judgePairs(devPairs, judged) | {"epoch": epoch}
        print(f"epoch {epoch}: dev catch {result['catchRate']}, false alarms {result['falseAlarmRate']}, "
              f"score {result['score']} ({time.time() - started:.0f}s)", flush=True)
        return result

    #Each label's accepted classes as a mask over the model's, for the loss -log(sum of accepted probabilities)
    masks = {label: torch.tensor([any(classes[name] == index for name in accepted) for index in range(len(classes))])
             for label, accepted in ACCEPTS.items()}
    trainable = [parameter for parameter in model.parameters() if parameter.requires_grad]
    optimizer = torch.optim.AdamW(trainable, lr=args.lr, weight_decay=0.01)
    steps = math.ceil(len(train) / (args.batch * args.accumulate)) * args.epochs
    scheduler = get_linear_schedule_with_warmup(optimizer, int(0.06 * steps), steps)

    def snapshot() -> dict:
        return {name: tensor.detach().cpu().clone() for name, tensor in model.named_parameters() if tensor.requires_grad}

    history = [evaluate(0)]
    best, bestState = history[0], snapshot()
    for epoch in range(1, args.epochs + 1):
        model.train()
        random.shuffle(train)
        started, total = time.time(), 0.0
        batches = [train[start:start + args.batch] for start in range(0, len(train), args.batch)]
        for step, chunk in enumerate(batches, start=1):
            batch = tokenizer([row["premise"] for row in chunk], [row["hypothesis"] for row in chunk], padding=True,
                              return_tensors="pt").to(device)
            logProbs = torch.log_softmax(model(**batch).logits.float(), dim=-1)
            mask = torch.stack([masks[row["label"]] for row in chunk]).to(device)
            rowLoss = -torch.logsumexp(logProbs.masked_fill(~mask, float("-inf")), dim=-1)
            rowWeights = torch.tensor([weights[row["label"]] for row in chunk], device=device)
            loss = (rowLoss * rowWeights).mean() / args.accumulate
            loss.backward()
            total += loss.item() * args.accumulate
            if step % args.accumulate == 0 or step == len(batches):
                torch.nn.utils.clip_grad_norm_(trainable, 1.0)
                optimizer.step()
                scheduler.step()
                optimizer.zero_grad()
            if step % 100 == 0:
                print(f"  epoch {epoch} step {step}/{len(batches)} loss {total / step:.4f} "
                      f"({time.time() - started:.0f}s)", flush=True)
        print(f"epoch {epoch}: train loss {total / len(batches):.4f} ({time.time() - started:.0f}s)")
        history.append(evaluate(epoch))
        if history[-1]["score"] > best["score"]:
            best, bestState = history[-1], snapshot()

    print(f"best: epoch {best['epoch']} (catch {best['catchRate']}, false alarms {best['falseAlarmRate']})")
    if args.limit and not args.out:
        return
    if best["epoch"] == 0:
        print("No epoch beat the base model; saving it anyway so it can be measured, but don't adopt it.")
    out = Path(args.out) if args.out else MODELS_DIR / date.today().isoformat()
    with torch.no_grad():
        for name, tensor in model.named_parameters():
            if name in bestState:
                tensor.copy_(bestState[name].to(tensor.device))
    #Saved in fp16 like the base checkpoint (half the size); trained in fp32
    merged = model.merge_and_unload().to("cpu", dtype=torch.float16)
    out.mkdir(parents=True, exist_ok=True)
    merged.save_pretrained(out)
    tokenizer.save_pretrained(out)
    (out / "training.json").write_text(json.dumps({
        "base": args.base, "rows": len(train), "devPairs": len(devPairs), "best": best, "history": history,
        "args": vars(args), "labelWeights": weights}, indent=2) + "\n", encoding="utf-8")
    print(f"saved {out}")


if __name__ == "__main__":
    main()
