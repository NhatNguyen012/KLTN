#!/usr/bin/env python3
"""End-to-End CLI Training Script for Mix-Head Self-Attention Causal Models.

Supports two architectures:
  --arch hierarchical  (DEFAULT / RECOMMENDED)
      Two-level HierarchicalMixHeadCausalHost: every line (Incoming, Parent, Current)
      runs Intra-Line Multi-Head Self-Attention over its tokens + MultiHeadLinePooling
      into K line heads (3 * K total) before Cross-Line Mix-Head Self-Attention.
  --arch flat          (LEGACY)
      MixHeadSelfAttentionCausalHost with EmbeddingBag(mean) per line.

Supports two data modes:
  --shards-dir  (PREFERRED) Load pre-built shards from build_dl_shards*.py.
  --data        (LEGACY)    Stream and tokenise raw JSON/JSON.GZ events.

Supports both single GPU and Kaggle Dual T4 (T4x2) DistributedDataParallel (DDP).
"""

from __future__ import annotations
import argparse
from functools import partial
import gzip
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import torch
import torch.distributed as dist
import torch.optim as optim
from torch.nn.parallel import DistributedDataParallel as DDP
from torch.utils.data import DataLoader, Dataset
from torch.utils.data.distributed import DistributedSampler

CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = next((p for p in CURRENT_DIR.parents if (p / "AGENTS.md").is_file()), CURRENT_DIR)

for p in (
    CURRENT_DIR,
    CURRENT_DIR.parent,
    PROJECT_ROOT,
    PROJECT_ROOT / "DL/code/preprocess",
    PROJECT_ROOT / "DATASET/Preprocess",
    PROJECT_ROOT / "ML/code/preprocess",
):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

try:
    from label_catalog import MultiTaskLabelCatalog
except ImportError:
    from DATASET.Preprocess.label_catalog import MultiTaskLabelCatalog

try:
    from causal_dataset import (
        CausalTripletDataset,
        TokenVocabulary,
        collate_causal_batch,
        collate_hierarchical_batch,
    )
except ImportError:
    from preprocess.causal_dataset import (
        CausalTripletDataset,
        TokenVocabulary,
        collate_causal_batch,
        collate_hierarchical_batch,
    )

try:
    from model_mixhead_attention import (
        HierarchicalMixHeadCausalHost,
        MixHeadSelfAttentionCausalHost,
    )
except ImportError:
    from preprocess.model_mixhead_attention import (
        HierarchicalMixHeadCausalHost,
        MixHeadSelfAttentionCausalHost,
    )

try:
    from trainer import MultiTaskTrainer, MultiTaskLoss
except ImportError:
    from preprocess.trainer import MultiTaskTrainer, MultiTaskLoss


def is_distributed() -> bool:
    return "WORLD_SIZE" in os.environ and int(os.environ["WORLD_SIZE"]) > 1


def init_distributed() -> tuple[int, int, int]:
    if is_distributed():
        rank = int(os.environ["RANK"])
        world_size = int(os.environ["WORLD_SIZE"])
        local_rank = int(os.environ["LOCAL_RANK"])
        torch.cuda.set_device(local_rank)
        dist.init_process_group(backend="nccl", init_method="env://")
        return rank, local_rank, world_size
    return 0, 0, 1


def setup_logger() -> logging.Logger:
    logger = logging.getLogger("TrainMixHeadAttention")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(
        logging.Formatter("[%(asctime)s] [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    )
    logger.addHandler(ch)
    return logger


class ShardDataset(Dataset):
    """Reads pre-built causal triplet shards produced by build_dl_shards*.py."""

    def __init__(self, shard_paths: List[Path]) -> None:
        self._samples: List[Dict[str, Any]] = []
        for sp in shard_paths:
            chunk = torch.load(sp, map_location="cpu", weights_only=False)
            self._samples.extend(chunk)

    def __len__(self) -> int:
        return len(self._samples)

    def __getitem__(self, idx: int) -> Dict[str, Any]:
        return self._samples[idx]


def _load_shard_datasets(
    shards_dir: Path,
    logger: logging.Logger,
    load_test: bool = False,
    max_train_shards: int = 0,
    max_val_shards: int = 0,
) -> tuple[ShardDataset, ShardDataset, Optional[ShardDataset], int]:
    manifest_path = shards_dir / "split_manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(
            f"split_manifest.json not found in {shards_dir}. "
            "Run build_dl_shards*.py first."
        )

    with manifest_path.open("r", encoding="utf-8") as f:
        manifest = json.load(f)

    vocab_size: int = manifest["vocab"]["vocab_size"]
    seed = manifest.get("seed") or manifest.get("source_split", {}).get("seed", 2)
    logger.info(
        f"Manifest: {manifest['total_samples']:,} total samples  "
        f"| vocab_size={vocab_size:,}  | seed={seed}"
    )

    splits_dict = manifest.get("split") or manifest.get("split_summary")
    if not splits_dict:
        raise KeyError("Neither 'split' nor 'split_summary' found in manifest!")

    def _load_split(split_name: str, limit: int = 0) -> ShardDataset:
        split_info = splits_dict[split_name]
        rel_shards = split_info["shards"]
        if limit and limit > 0:
            rel_shards = rel_shards[:limit]
        shard_files = [shards_dir / rel for rel in rel_shards]
        missing = [p for p in shard_files if not p.exists()]
        if missing:
            raise FileNotFoundError(
                f"Missing {len(missing)} shard(s) for {split_name}: {missing[:3]} …"
            )
        ds = ShardDataset(shard_files)
        logger.info(
            f"  [{split_name}] {len(ds):,} samples from {len(shard_files)} shards"
        )
        return ds

    train_ds = _load_split("train", max_train_shards)
    val_ds = _load_split("val", max_val_shards)
    if load_test:
        test_ds = _load_split("test")
    else:
        test_info = splits_dict.get("test", {})
        n_test = test_info.get("n_samples", 0)
        n_shards = len(test_info.get("shards", []))
        logger.info(
            f"  [test] {n_test:,} samples from {n_shards} shards (deferred to evaluation to save RAM)"
        )
        test_ds = None

    return train_ds, val_ds, test_ds, vocab_size


def load_events(data_path: str, max_events: int = 50_000) -> list[dict]:
    records: list[dict] = []
    p = Path(data_path)
    if not p.exists():
        raise FileNotFoundError(f"Events data file not found: {data_path}")
    opener = gzip.open if str(data_path).endswith(".gz") else open
    with opener(data_path, "rt", encoding="utf-8") as f:
        for i, line in enumerate(f):
            if max_events and i >= max_events:
                break
            if line.strip():
                records.append(json.loads(line))
    return records


def main():
    parser = argparse.ArgumentParser(
        description="Train Mix-Head Self-Attention Causal Model (Peter Bloem)"
    )

    data_group = parser.add_mutually_exclusive_group()
    data_group.add_argument(
        "--shards-dir",
        default=None,
        help="(PREFERRED) Directory of pre-built DL shards",
    )
    data_group.add_argument(
        "--data",
        default=str(PROJECT_ROOT / "DL/code/others/sample_multitask_cohort_42k.json.gz"),
        help="(LEGACY) Path to raw eCAR events file (.json.gz)",
    )

    parser.add_argument(
        "--labels",
        default=str(PROJECT_ROOT / "DATASET/Preprocess/output/optc_multitask_labels_v1.json"),
        help="[Legacy mode only] Path to sidecar multi-task labels catalog",
    )
    parser.add_argument(
        "--vocab",
        default=str(PROJECT_ROOT / "DL/code/output/dl_vocab.json"),
        help="[Legacy mode only] Path to frozen dl_vocab.json",
    )

    # --- Architecture & hyper-params ---
    parser.add_argument(
        "--arch",
        choices=["hierarchical", "flat"],
        default="hierarchical",
        help="hierarchical = per-line Multi-Head Self-Attention + Multi-Head Pooling; flat = legacy EmbeddingBag",
    )
    parser.add_argument("--epochs", type=int, default=5)
    parser.add_argument("--batch-size", type=int, default=128, help="Batch size per GPU")
    parser.add_argument("--lr", type=float, default=1e-3)
    parser.add_argument("--embed-dim", type=int, default=128)
    parser.add_argument("--num-heads", type=int, default=4, help="Cross-line attention heads")
    parser.add_argument("--num-intra-heads", type=int, default=4, help="Intra-line attention heads per line")
    parser.add_argument("--num-line-heads", type=int, default=4, help="Output heads extracted per line (3*K total)")
    parser.add_argument("--intra-blocks", type=int, default=1, help="Intra-line Transformer blocks")
    parser.add_argument("--blocks", type=int, default=2, help="Cross-line Transformer blocks")
    parser.add_argument("--max-tokens-per-line", type=int, default=256)
    parser.add_argument("--num-workers", type=int, default=2)
    parser.add_argument("--amp", action="store_true", help="Enable CUDA AMP FP16 mixed precision")

    # --- Shard subset controls for local smoke/validation runs ---
    parser.add_argument("--max-train-shards", type=int, default=0, help="0 = load all train shards")
    parser.add_argument("--max-val-shards", type=int, default=0, help="0 = load all val shards")
    parser.add_argument("--max-test-shards", type=int, default=0, help="0 = load all test shards")
    parser.add_argument("--eval-test", action="store_true", help="Evaluate best checkpoint on test shards and export error traceback")
    parser.add_argument("--vocab-json", default=None, help="Optional vocab JSON path for decoding traceback tokens")

    # --- Legacy mode only ---
    parser.add_argument("--max-events", type=int, default=50_000)

    parser.add_argument(
        "--output-model",
        default=str(PROJECT_ROOT / "DL/code/output/mixhead_hierarchical_multitask.pt"),
    )
    args = parser.parse_args()

    rank, local_rank, world_size = init_distributed()
    is_main = rank == 0

    logger = setup_logger()
    if is_main:
        logger.info(
            f"Initializing Mix-Head Training (arch={args.arch}, World={world_size}, LocalRank={local_rank}, AMP={args.amp})"
        )

    if args.shards_dir is not None:
        shards_dir = Path(args.shards_dir)
        if is_main:
            logger.info(f"[SHARD MODE] Loading from: {shards_dir}")
        train_dataset, val_dataset, test_dataset, vocab_size = _load_shard_datasets(
            shards_dir,
            logger,
            max_train_shards=args.max_train_shards,
            max_val_shards=args.max_val_shards,
        )
        model_vocab_size = vocab_size + 100
    else:
        if is_main:
            logger.info(f"[LEGACY MODE] Loading raw events from: {args.data} (max {args.max_events:,})")
        catalog = MultiTaskLabelCatalog(args.labels)
        vocab_path = Path(args.vocab)
        if vocab_path.exists():
            vocab = TokenVocabulary.from_vocab_file(vocab_path)
            if is_main:
                logger.info(f"  Loaded vocab from {vocab_path} ({len(vocab):,} tokens)")
        else:
            vocab = TokenVocabulary(max_tokens=15_000)
            if is_main:
                logger.warning(f"  Vocab file not found ({vocab_path}), auto-building from training data")

        records = load_events(args.data, args.max_events)
        full_dataset = CausalTripletDataset(records, catalog, vocab=vocab)
        vocab.frozen = True
        train_dataset, val_dataset = full_dataset.split(train_ratio=0.8, seed=42, stratify=True)
        test_dataset = None
        vocab_size = len(vocab)
        model_vocab_size = vocab_size + 100

    if is_main:
        logger.info(f"  Train: {len(train_dataset):,}  Val: {len(val_dataset):,}")
        if test_dataset is not None:
            logger.info(f"  Test:  {len(test_dataset):,}")
        logger.info(f"  Model vocab size: {model_vocab_size:,}")

    if is_distributed():
        train_sampler = DistributedSampler(train_dataset, num_replicas=world_size, rank=rank, shuffle=True)
        val_sampler = DistributedSampler(val_dataset, num_replicas=world_size, rank=rank, shuffle=False)
    else:
        train_sampler = None
        val_sampler = None

    if args.arch == "hierarchical":
        collate_fn = partial(collate_hierarchical_batch, max_tokens_per_line=args.max_tokens_per_line)
    else:
        collate_fn = collate_causal_batch

    train_loader = DataLoader(
        train_dataset,
        batch_size=args.batch_size,
        shuffle=(train_sampler is None),
        sampler=train_sampler,
        collate_fn=collate_fn,
        num_workers=args.num_workers,
        pin_memory=True,
    )
    val_loader = DataLoader(
        val_dataset,
        batch_size=args.batch_size,
        shuffle=False,
        sampler=val_sampler,
        collate_fn=collate_fn,
        num_workers=args.num_workers,
        pin_memory=True,
    )

    if is_main:
        logger.info(f"Train batches/GPU: {len(train_loader)}  Val batches/GPU: {len(val_loader)}")

    device = torch.device(f"cuda:{local_rank}" if torch.cuda.is_available() else "cpu")
    if is_main:
        logger.info(f"Primary training device: {device}")

    if args.arch == "hierarchical":
        model = HierarchicalMixHeadCausalHost(
            vocab_size=model_vocab_size,
            embed_dim=args.embed_dim,
            num_heads=args.num_heads,
            num_intra_heads=args.num_intra_heads,
            num_line_heads=args.num_line_heads,
            ff_dim=args.embed_dim * 2,
            num_intra_blocks=args.intra_blocks,
            num_transformer_blocks=args.blocks,
            num_scenarios=4,
            num_stages=10,
            max_tokens_per_line=args.max_tokens_per_line,
            enable_il_adapter=True,
        ).to(device)
    else:
        model = MixHeadSelfAttentionCausalHost(
            vocab_size=model_vocab_size,
            embed_dim=args.embed_dim,
            num_heads=args.num_heads,
            ff_dim=args.embed_dim * 2,
            num_transformer_blocks=args.blocks,
            num_scenarios=4,
            num_stages=10,
            enable_il_adapter=True,
        ).to(device)

    if is_main:
        n_params = sum(p.numel() for p in model.parameters())
        logger.info(f"Model params: {n_params:,}")

    if is_distributed():
        model = DDP(model, device_ids=[local_rank], output_device=local_rank)

    optimizer = optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-4)
    scheduler = optim.lr_scheduler.CosineAnnealingLR(
        optimizer, T_max=max(1, args.epochs), eta_min=args.lr * 0.05
    )
    criterion = MultiTaskLoss(weight_binary=1.0, weight_scenario=0.5, weight_stage=0.8)
    trainer = MultiTaskTrainer(model, optimizer, criterion=criterion, device=device, use_amp=args.amp)

    best_val_f1 = 0.0
    for epoch in range(1, args.epochs + 1):
        if train_sampler is not None:
            train_sampler.set_epoch(epoch)

        t0 = time.time()
        train_metrics = trainer.train_epoch(train_loader)
        val_metrics = trainer.evaluate(val_loader)
        scheduler.step()
        elapsed = time.time() - t0

        if is_main:
            logger.info(
                f"Epoch {epoch:02d}/{args.epochs:02d} [{elapsed:.1f}s] - "
                f"Train Loss: {train_metrics['train_loss']:.4f} | "
                f"Val Loss: {val_metrics['val_loss']:.4f} | "
                f"Binary F1: {val_metrics['binary_f1']*100:.2f}% | "
                f"Scenario F1: {val_metrics['scenario_f1_macro']*100:.2f}% | "
                f"Stage F1: {val_metrics['stage_f1_macro']*100:.2f}%"
            )

            if val_metrics["binary_f1"] >= best_val_f1:
                best_val_f1 = val_metrics["binary_f1"]
                out_path = Path(args.output_model)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                raw_model = model.module if hasattr(model, "module") else model

                ckpt: Dict[str, Any] = {
                    "epoch": epoch,
                    "model_state_dict": raw_model.state_dict(),
                    "val_metrics": val_metrics,
                    "vocab_size": vocab_size,
                    "model_vocab_size": model_vocab_size,
                    "arch_type": args.arch,
                    "arch": {
                        "arch_type": args.arch,
                        "embed_dim": args.embed_dim,
                        "num_heads": args.num_heads,
                        "num_intra_heads": args.num_intra_heads,
                        "num_line_heads": args.num_line_heads,
                        "num_intra_blocks": args.intra_blocks,
                        "num_transformer_blocks": args.blocks,
                        "ff_dim": args.embed_dim * 2,
                        "num_scenarios": 4,
                        "num_stages": 10,
                        "max_tokens_per_line": args.max_tokens_per_line,
                        "enable_il_adapter": True,
                    },
                    "data_mode": "shards" if args.shards_dir else "legacy",
                    "shards_dir": str(args.shards_dir) if args.shards_dir else None,
                }
                if args.shards_dir:
                    ckpt["shards_manifest"] = str(Path(args.shards_dir) / "split_manifest.json")

                tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
                torch.save(ckpt, tmp_path)
                os.replace(tmp_path, out_path)
                logger.info(f"Saved best model checkpoint → {out_path}")

    if is_main:
        logger.info(f"Training complete. Best Binary F1: {best_val_f1*100:.2f}%")

    if is_main and args.eval_test and args.shards_dir is not None:
        _run_test_eval_and_traceback(args, Path(args.shards_dir), Path(args.output_model), collate_fn, device, logger)

    if is_distributed():
        dist.destroy_process_group()


def _load_id2tok(vocab_hint: Optional[str], shards_dir: Path) -> Dict[int, str]:
    candidates = [
        Path(vocab_hint) if vocab_hint else None,
        shards_dir.parent / "dl_vocab.json",
        PROJECT_ROOT / "DL/code/output/dl_vocab.json",
    ]
    for vp in candidates:
        if vp and vp.is_file():
            raw = json.loads(vp.read_text(encoding="utf-8"))
            if "<pad>" in raw:
                return {int(v): str(k) for k, v in raw.items()}
            out = {int(v) + 3: str(k) for k, v in raw.items()}
            out.update({0: "<pad>", 1: "<unk>", 2: "<none>"})
            return out
    return {0: "<pad>", 1: "<unk>", 2: "<none>"}


def _run_test_eval_and_traceback(
    args: argparse.Namespace,
    shards_dir: Path,
    ckpt_path: Path,
    collate_fn: Any,
    device: torch.device,
    logger: logging.Logger,
) -> None:
    import numpy as np
    from sklearn.metrics import average_precision_score, confusion_matrix, precision_recall_fscore_support, roc_auc_score
    from label_catalog import SCENARIO_MAP, STAGE_MAP

    if not ckpt_path.is_file():
        logger.warning(f"Skipping test eval: checkpoint missing at {ckpt_path}")
        return

    manifest = json.loads((shards_dir / "split_manifest.json").read_text(encoding="utf-8"))
    split_map = manifest.get("split") or manifest.get("split_summary", {})
    rel_test = split_map["test"]["shards"]
    if args.max_test_shards and args.max_test_shards > 0:
        rel_test = rel_test[: args.max_test_shards]
    test_ds = ShardDataset([shards_dir / rel for rel in rel_test])
    test_loader = DataLoader(
        test_ds, batch_size=max(args.batch_size, 256), shuffle=False,
        collate_fn=collate_fn, num_workers=args.num_workers, pin_memory=True,
    )

    ckpt = torch.load(ckpt_path, map_location=device, weights_only=False)
    arch = ckpt["arch"]
    arch_type = ckpt.get("arch_type") or arch.get("arch_type", args.arch)
    if arch_type == "hierarchical":
        eval_model = HierarchicalMixHeadCausalHost(
            vocab_size=ckpt["model_vocab_size"],
            embed_dim=arch["embed_dim"],
            num_heads=arch["num_heads"],
            num_intra_heads=arch.get("num_intra_heads", 4),
            num_line_heads=arch.get("num_line_heads", 4),
            ff_dim=arch["ff_dim"],
            num_intra_blocks=arch.get("num_intra_blocks", 1),
            num_transformer_blocks=arch["num_transformer_blocks"],
            num_scenarios=arch["num_scenarios"],
            num_stages=arch["num_stages"],
            max_tokens_per_line=arch.get("max_tokens_per_line", 256),
            enable_il_adapter=arch.get("enable_il_adapter", True),
        ).to(device)
    else:
        eval_model = MixHeadSelfAttentionCausalHost(
            vocab_size=ckpt["model_vocab_size"],
            embed_dim=arch["embed_dim"],
            num_heads=arch["num_heads"],
            ff_dim=arch["ff_dim"],
            num_transformer_blocks=arch["num_transformer_blocks"],
            num_scenarios=arch["num_scenarios"],
            num_stages=arch["num_stages"],
            enable_il_adapter=arch.get("enable_il_adapter", True),
        ).to(device)
    eval_model.load_state_dict(ckpt["model_state_dict"])
    eval_model.eval()

    y_bt, y_bp, y_sct, y_scp, y_stt, y_stp = [], [], [], [], [], []
    fp_list, fn_list, sc_err_list, st_err_list = [], [], [], []
    id2tok = _load_id2tok(args.vocab_json, shards_dir)
    idx_base = 0
    max_per_bucket = 300

    with torch.no_grad():
        for batch in test_loader:
            with torch.amp.autocast("cuda", enabled=(args.amp and device.type == "cuda")):
                if "per_line_inputs" in batch:
                    per_line = tuple((ids_l.to(device), m_l.to(device)) for ids_l, m_l in batch["per_line_inputs"])
                    out = eval_model(per_line_inputs=per_line)
                else:
                    out = eval_model(batch["token_ids"].to(device), batch["offsets"].to(device), batch["batch_size"])

            probs = torch.sigmoid(out["binary_logits"].float()).cpu().numpy()
            sc_p = torch.argmax(out["scenario_logits"].float(), dim=-1).cpu().numpy()
            st_p = torch.argmax(out["stage_logits"].float(), dim=-1).cpu().numpy()
            lw = out["line_weights"].float().cpu().numpy() if "line_weights" in out else None
            lhw = out["line_head_weights"].float().cpu().numpy() if "line_head_weights" in out else None

            bt = batch["target_binary"].numpy().astype(int)
            sct = batch["target_scenario"].numpy().astype(int)
            stt = batch["target_stage"].numpy().astype(int)

            y_bt.extend(bt.tolist())
            y_bp.extend(probs.tolist())
            y_sct.extend(sct.tolist())
            y_scp.extend(sc_p.tolist())
            y_stt.extend(stt.tolist())
            y_stp.extend(st_p.tolist())

            for i in range(len(bt)):
                pred_b = int(probs[i] >= 0.5)
                need_fp = pred_b == 1 and bt[i] == 0 and len(fp_list) < max_per_bucket
                need_fn = pred_b == 0 and bt[i] == 1 and len(fn_list) < max_per_bucket
                need_sc = int(sc_p[i]) != int(sct[i]) and len(sc_err_list) < max_per_bucket
                need_st = int(st_p[i]) != int(stt[i]) and len(st_err_list) < max_per_bucket
                if not (need_fp or need_fn or need_sc or need_st):
                    continue
                s = test_ds[idx_base + i]
                rec = {
                    "test_index": int(idx_base + i),
                    "event_uuid": s.get("event_uuid", ""),
                    "pred_prob": round(float(probs[i]), 6),
                    "true_binary": int(bt[i]),
                    "pred_binary": pred_b,
                    "true_scenario": SCENARIO_MAP.get(int(sct[i]), str(sct[i])),
                    "pred_scenario": SCENARIO_MAP.get(int(sc_p[i]), str(sc_p[i])),
                    "true_stage": STAGE_MAP.get(int(stt[i]), str(stt[i])),
                    "pred_stage": STAGE_MAP.get(int(st_p[i]), str(st_p[i])),
                    "line_weights": [round(float(v), 4) for v in lw[i]] if lw is not None else None,
                    "line_head_weights": [round(float(v), 4) for v in lhw[i]] if lhw is not None else None,
                    "E_incoming": [id2tok.get(int(t), f"<id:{t}>") for t in s.get("incoming_ids", [])],
                    "E_parent": [id2tok.get(int(t), f"<id:{t}>") for t in s.get("parent_ids", [])],
                    "E_current": [id2tok.get(int(t), f"<id:{t}>") for t in s.get("current_ids", [])],
                }
                if need_fp:
                    fp_list.append(dict(rec, error_type="FP"))
                if need_fn:
                    fn_list.append(dict(rec, error_type="FN"))
                if need_sc:
                    sc_err_list.append(dict(rec, error_type="SCENARIO_ERR"))
                if need_st:
                    st_err_list.append(dict(rec, error_type="STAGE_ERR"))
            idx_base += len(bt)

    y_bt_arr = np.asarray(y_bt, dtype=np.int64)
    y_prob_arr = np.asarray(y_bp, dtype=np.float32)
    y_pred_arr = (y_prob_arr >= 0.5).astype(np.int64)
    p_b, r_b, f1_b, _ = precision_recall_fscore_support(y_bt_arr, y_pred_arr, average="binary", zero_division=0)
    cm_bin = confusion_matrix(y_bt_arr, y_pred_arr, labels=[0, 1])
    tn, fp, fn, tp = [int(x) for x in cm_bin.ravel()]

    stem = ckpt_path.with_suffix("")
    metrics_path = Path(f"{stem}_test_metrics.json")
    trace_path = Path(f"{stem}_error_traceback.json")

    metrics_payload = {
        "arch_type": arch_type,
        "test_samples": len(y_bt),
        "binary": {
            "tp": tp, "fp": fp, "tn": tn, "fn": fn,
            "precision": float(p_b), "recall": float(r_b), "f1": float(f1_b),
            "fpr": float(fp / max(1, fp + tn)),
            "pr_auc": float(average_precision_score(y_bt_arr, y_prob_arr)),
            "roc_auc": float(roc_auc_score(y_bt_arr, y_prob_arr)),
        },
        "cm_scenario": confusion_matrix(y_sct, y_scp, labels=[0, 1, 2, 3]).tolist(),
    }
    metrics_path.write_text(json.dumps(metrics_payload, indent=2), encoding="utf-8")

    trace_payload = {
        "checkpoint": str(ckpt_path),
        "test_samples": len(y_bt),
        "counts": {"fp_total": fp, "fn_total": fn, "scenario_err_sampled": len(sc_err_list), "stage_err_sampled": len(st_err_list)},
        "false_positives": fp_list,
        "false_negatives": fn_list,
        "scenario_errors": sc_err_list,
        "stage_errors": st_err_list,
    }
    trace_path.write_text(json.dumps(trace_payload, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.info(f"Exported test metrics → {metrics_path}")
    logger.info(f"Exported error traceback → {trace_path}")


if __name__ == "__main__":
    main()
