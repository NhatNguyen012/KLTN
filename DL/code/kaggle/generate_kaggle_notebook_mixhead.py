#!/usr/bin/env python3
"""Generate the Kaggle Dual T4 (T4x2) Jupyter Notebook for Hierarchical Mix-Head Self-Attention."""

import json
from pathlib import Path

nb_path = Path("/mnt/SSD_Data/optc/DL/code/kaggle/Mix-Head.ipynb")


def _lines(src: str) -> list[str]:
    lines = src.splitlines(keepends=True)
    return lines


cells = [
    {
        "cell_type": "markdown",
        "metadata": {},
        "source": _lines(
            """# Hierarchical Mix-Head Self-Attention Causal Host Architecture (DARPA OpTC)
### Full-Corpus Training — Accelerated on Kaggle Dual GPU (NVIDIA Tesla T4 x 2)

**Theoretical Foundation:**
Inspired by Peter Bloem's *Transformers from Scratch* ([peterbloem.nl/blog/transformers](https://peterbloem.nl/blog/transformers)), Mixed-Type Feature Interaction, and Modular Continual Learning.

**Two-Level Mix-Head Architecture (`HierarchicalMixHeadCausalHost`):**
1. **3 Causal Provenance Lines ($L=3$):**
   - `Line 0 (E_incoming)`: Past cross-process / incoming interactions.
   - `Line 1 (E_parent)`: Past parent process ancestry, launcher, and path role.
   - `Line 2 (E_current)`: Current event tokens (action, command-line AST, switches, file/registry, network flow).
2. **Level 1 — Intra-Line Multi-Head Self-Attention ("Each Line Has Multiple Heads"):**
   - Preserves **all tokens** inside each Line (replaces early `EmbeddingBag(mean)` collapse).
   - Runs `Intra-Line TransformerBlock` (`num_intra_heads = 4`) across tokens within each Line.
   - Uses **`MultiHeadLinePooling`** (`num_line_heads = K = 4` heads per Line) to extract $3 \times K = 12$ specialized Line-Head tokens.
3. **Level 2 — Cross-Line Mix-Head Self-Attention:**
   - Mixes all $12$ Line-Head tokens across `Incoming`, `Parent`, and `Current` via `TransformerCausalBlock` (`num_heads = 4`, `blocks = 2`).
4. **Incremental Learning (IL) Adapter + 3 Multi-Task Heads:**
   - `IncrementalLearningAdapter` + `freeze_base_for_il()` + Binary / Scenario (4) / MITRE Stage (10) heads.
"""
        ),
    },
    {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": _lines(
            """# ── Cell 1: Hardware & Dual GPU Audit ──────────────────────────────────────
import os, sys, torch

print('=== HARDWARE & GPU AUDIT ===')
print(f'PyTorch Version : {torch.__version__}')
print(f'CUDA Available  : {torch.cuda.is_available()}')
num_gpus = torch.cuda.device_count()
print(f'GPU Count       : {num_gpus}')

if num_gpus >= 2:
    for i in range(num_gpus):
        props = torch.cuda.get_device_properties(i)
        print(f'  [GPU {i}] {props.name} | VRAM: {props.total_memory / (1024**3):.2f} GB')
    print('SUCCESS: Dual T4 GPUs detected — DDP + FP16 AMP mode ready.')
elif num_gpus == 1:
    props = torch.cuda.get_device_properties(0)
    print(f'  [GPU 0] {props.name} | VRAM: {props.total_memory / (1024**3):.2f} GB')
    print('NOTE: Single GPU detected.')
else:
    print('WARNING: No GPU detected — CPU mode.')
"""
        ),
    },
    {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": _lines(
            """# ── Cell 2: Resolve Paths (Kaggle & Local Fallback) ────────────────────────
import json
import os
import sys
from pathlib import Path

possible_pkg_dirs = [
    Path("/kaggle/input/datasets/ngkimngn/dl-optc/causal_bilstm_pkg"),
    Path("/kaggle/input/dl-optc/causal_bilstm_pkg"),
    Path("/mnt/SSD_Data/optc/DL/code/preprocess"),
]
pkg_dir = next((p for p in possible_pkg_dirs if p.exists() and (p / "label_catalog.py").exists()), None)
if pkg_dir is None and Path("/kaggle/input").exists():
    for p in Path("/kaggle/input").rglob("label_catalog.py"):
        pkg_dir = p.parent
        break

if pkg_dir and str(pkg_dir) not in sys.path:
    sys.path.insert(0, str(pkg_dir))

possible_data_dirs = [
    Path("/kaggle/input/datasets/ngkimngn/dl-optc/data"),
    Path("/kaggle/input/dl-optc/data"),
    Path("/mnt/SSD_Data/optc/DL/code/others"),
]
data_dir = next((p for p in possible_data_dirs if p.exists()), None)
if data_dir is None and Path("/kaggle/input").exists():
    for p in Path("/kaggle/input").rglob("dl_vocab.json"):
        data_dir = p.parent
        break

possible_shard_dirs = [
    Path("/kaggle/input/datasets/ngkimngn/dl-optc/dl_shards"),
    Path("/kaggle/input/dl-optc-shards/dl_shards"),
    Path("/kaggle/input/dl-optc/dl_shards"),
    Path("/kaggle/input/dl-optc"),
    Path("/mnt/SSD_Data/optc/DL/code/output/dl_shards"),
]
shards_dir = next((p for p in possible_shard_dirs if (p / "split_manifest.json").exists()), None)
if shards_dir is None and Path("/kaggle/input").exists():
    for p in Path("/kaggle/input").rglob("split_manifest.json"):
        shards_dir = p.parent
        break

vocab_path = (data_dir / "dl_vocab.json") if data_dir and (data_dir / "dl_vocab.json").exists() else None
print(f"pkg_dir    : {pkg_dir}")
print(f"data_dir   : {data_dir}")
print(f"shards_dir : {shards_dir}")
print(f"vocab_path : {vocab_path}")

if shards_dir is None:
    raise FileNotFoundError("CRITICAL: dl_shards/ (split_manifest.json) not found!")

with (shards_dir / "split_manifest.json").open() as f:
    manifest = json.load(f)

split_map = manifest.get("split") or manifest.get("split_summary", {})
print("=== SHARD MANIFEST ===")
print(f"  Total samples : {manifest.get('total_samples', 0):,}")
print(f"  Vocab size    : {manifest['vocab']['vocab_size']:,}")
for sname in ("train", "val", "test"):
    info = split_map.get(sname, {})
    print(f"  [{sname:5s}] {info.get('n_samples', 0):>10,} samples across {len(info.get('shards', []))} shards")
"""
        ),
    },
    {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": _lines(
            """# ── Cell 3: Full-Corpus Hierarchical Mix-Head Training (Dual GPU DDP + AMP) ─
import subprocess

train_script = next(
    (p for p in [
        (pkg_dir / "train_mixhead_attention.py") if pkg_dir else None,
        Path("/kaggle/input/datasets/ngkimngn/dl-optc/causal_bilstm_pkg/train_mixhead_attention.py"),
        Path("/mnt/SSD_Data/optc/DL/code/preprocess/train_mixhead_attention.py"),
    ] if p and p.exists()),
    None,
)
if train_script is None and Path("/kaggle/input").exists():
    for p in Path("/kaggle/input").rglob("train_mixhead_attention.py"):
        train_script = p
        break
if train_script is None:
    raise FileNotFoundError("Could not locate train_mixhead_attention.py!")

work_dir = Path("/kaggle/working") if Path("/kaggle/working").exists() else Path("/mnt/SSD_Data/optc/DL/code/output")
output_model_path = work_dir / "mixhead_hierarchical_t4x2_full.pt"

cmd = (
    f"torchrun --nproc_per_node={max(num_gpus, 1)} {train_script} "
    f"--shards-dir {shards_dir} "
    f"--arch hierarchical "
    f"--epochs 10 "
    f"--batch-size 256 "
    f"--lr 0.001 "
    f"--embed-dim 128 "
    f"--num-intra-heads 4 "
    f"--num-line-heads 4 "
    f"--num-heads 4 "
    f"--intra-blocks 1 "
    f"--blocks 2 "
    f"--num-workers 2 "
    f"--amp "
    f"--output-model {output_model_path}"
)
print("Executing Full-Corpus Hierarchical Mix-Head Training:\\n" + cmd)
!{cmd}
"""
        ),
    },
    {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": _lines(
            """# ── Cell 4: Full Test Evaluation (1.25M) + Metrics & Confusion Matrices ────
from functools import partial
import numpy as np
import matplotlib.pyplot as plt
from sklearn.metrics import (
    average_precision_score,
    classification_report,
    confusion_matrix,
    precision_recall_fscore_support,
    roc_auc_score,
)
from torch.utils.data import DataLoader

from label_catalog import SCENARIO_MAP, STAGE_MAP
from causal_dataset import collate_causal_batch, collate_hierarchical_batch
from model_mixhead_attention import HierarchicalMixHeadCausalHost, MixHeadSelfAttentionCausalHost
from train_mixhead_attention import ShardDataset

ckpt_file = Path(output_model_path)
if not ckpt_file.exists():
    raise FileNotFoundError(f"Checkpoint not found at {ckpt_file}. Run Cell 3 first.")

device = torch.device("cuda:0" if torch.cuda.is_available() else "cpu")
ckpt = torch.load(ckpt_file, map_location=device, weights_only=False)
arch = ckpt["arch"]
arch_type = ckpt.get("arch_type") or arch.get("arch_type", "hierarchical")
model_vocab_size = ckpt["model_vocab_size"]
print(f"Loaded checkpoint: epoch={ckpt['epoch']}  arch={arch_type}  vocab_rows={model_vocab_size:,}")

if arch_type == "hierarchical":
    model = HierarchicalMixHeadCausalHost(
        vocab_size=model_vocab_size,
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
    eval_collate = partial(collate_hierarchical_batch, max_tokens_per_line=arch.get("max_tokens_per_line", 256))
else:
    model = MixHeadSelfAttentionCausalHost(
        vocab_size=model_vocab_size,
        embed_dim=arch["embed_dim"],
        num_heads=arch["num_heads"],
        ff_dim=arch["ff_dim"],
        num_transformer_blocks=arch["num_transformer_blocks"],
        num_scenarios=arch["num_scenarios"],
        num_stages=arch["num_stages"],
        enable_il_adapter=arch.get("enable_il_adapter", True),
    ).to(device)
    eval_collate = collate_causal_batch

model.load_state_dict(ckpt["model_state_dict"])
model.eval()

test_shards = [shards_dir / rel for rel in split_map["test"]["shards"]]
test_ds = ShardDataset(test_shards)
test_loader = DataLoader(test_ds, batch_size=512, shuffle=False, collate_fn=eval_collate, num_workers=2, pin_memory=True)
print(f"Evaluating on {len(test_ds):,} test samples...")

y_bin_true, y_bin_prob = [], []
y_sc_true, y_sc_pred = [], []
y_st_true, y_st_pred = [], []
sample_cross_attn = []
sample_line_head_weights = []
fp_trace, fn_trace, sc_err_trace, st_err_trace = [], [], [], []
MAX_TRACE = 300

id2tok = {0: "<pad>", 1: "<unk>", 2: "<none>"}
if vocab_path and Path(vocab_path).is_file():
    raw_v = json.loads(Path(vocab_path).read_text(encoding="utf-8"))
    if "<pad>" in raw_v:
        id2tok = {int(v): str(k) for k, v in raw_v.items()}
    else:
        id2tok.update({int(v) + 3: str(k) for k, v in raw_v.items()})

idx_offset = 0
with torch.no_grad():
    for batch in test_loader:
        with torch.amp.autocast("cuda", enabled=(device.type == "cuda")):
            if "per_line_inputs" in batch:
                per_line = tuple((ids_l.to(device), m_l.to(device)) for ids_l, m_l in batch["per_line_inputs"])
                out = model(per_line_inputs=per_line)
            else:
                out = model(batch["token_ids"].to(device), batch["offsets"].to(device), batch["batch_size"])

        probs = torch.sigmoid(out["binary_logits"].float()).cpu().numpy()
        sc_p = torch.argmax(out["scenario_logits"].float(), dim=-1).cpu().numpy()
        st_p = torch.argmax(out["stage_logits"].float(), dim=-1).cpu().numpy()
        lw = out["line_weights"].float().cpu().numpy() if "line_weights" in out else None
        lhw = out["line_head_weights"].float().cpu().numpy() if "line_head_weights" in out else None

        bt = batch["target_binary"].numpy().astype(int)
        sct = batch["target_scenario"].numpy().astype(int)
        stt = batch["target_stage"].numpy().astype(int)

        y_bin_true.extend(bt)
        y_bin_prob.extend(probs)
        y_sc_true.extend(sct)
        y_sc_pred.extend(sc_p)
        y_st_true.extend(stt)
        y_st_pred.extend(st_p)

        for i in range(len(bt)):
            pb = int(probs[i] >= 0.5)
            need_fp = pb == 1 and bt[i] == 0 and len(fp_trace) < MAX_TRACE
            need_fn = pb == 0 and bt[i] == 1 and len(fn_trace) < MAX_TRACE
            need_sc = int(sc_p[i]) != int(sct[i]) and len(sc_err_trace) < MAX_TRACE
            need_st = int(st_p[i]) != int(stt[i]) and len(st_err_trace) < MAX_TRACE
            if not (need_fp or need_fn or need_sc or need_st):
                continue
            s = test_ds[idx_offset + i]
            rec = {
                "test_index": int(idx_offset + i),
                "event_uuid": s.get("event_uuid", ""),
                "pred_prob": round(float(probs[i]), 6),
                "true_binary": int(bt[i]),
                "pred_binary": pb,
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
                fp_trace.append(dict(rec, error_type="FP"))
            if need_fn:
                fn_trace.append(dict(rec, error_type="FN"))
            if need_sc:
                sc_err_trace.append(dict(rec, error_type="SCENARIO_ERR"))
            if need_st:
                st_err_trace.append(dict(rec, error_type="STAGE_ERR"))
        idx_offset += len(bt)

        if len(sample_cross_attn) < 5:
            sample_cross_attn.append(out["attention_maps"][0].float().cpu())
            if "line_head_weights" in out:
                sample_line_head_weights.append(out["line_head_weights"].float().cpu())

y_bin_true = np.asarray(y_bin_true, dtype=np.int64)
y_bin_prob = np.asarray(y_bin_prob, dtype=np.float32)
y_bin_pred = (y_bin_prob >= 0.5).astype(np.int64)

p_b, r_b, f1_b, _ = precision_recall_fscore_support(y_bin_true, y_bin_pred, average="binary", zero_division=0)
pr_auc = float(average_precision_score(y_bin_true, y_bin_prob))
roc_auc = float(roc_auc_score(y_bin_true, y_bin_prob))
cm_bin = confusion_matrix(y_bin_true, y_bin_pred, labels=[0, 1])
tn, fp, fn, tp = [int(x) for x in cm_bin.ravel()]
fpr = fp / max(1, fp + tn)

print("\\n=================== HEAD 1: BINARY DETECTION ===================")
print(f"Precision={p_b:.4f}  Recall={r_b:.4f}  F1={f1_b:.4f}  FPR={fpr*100:.4f}%  PR-AUC={pr_auc:.4f}  ROC-AUC={roc_auc:.4f}")
print(classification_report(y_bin_true, y_bin_pred, target_names=["Benign", "Malicious"], digits=4))

sc_names = [SCENARIO_MAP[i] for i in range(4)]
print("================ HEAD 2: SCENARIO ATTRIBUTION ==================")
print(classification_report(y_sc_true, y_sc_pred, target_names=sc_names, digits=4))
cm_sc = confusion_matrix(y_sc_true, y_sc_pred, labels=[0, 1, 2, 3])

unique_stages = sorted(set(y_st_true) | set(y_st_pred))
st_names = [STAGE_MAP[i] for i in unique_stages]
print("================ HEAD 3: MITRE ATT&CK TACTICS ==================")
print(classification_report(y_st_true, y_st_pred, labels=unique_stages, target_names=st_names, digits=4))
cm_st = confusion_matrix(y_st_true, y_st_pred, labels=unique_stages)

# Save metrics JSON + rounded-box Confusion Matrices
metrics_out = {
    "arch_type": arch_type,
    "epoch": int(ckpt["epoch"]),
    "binary": {"tp": tp, "fp": fp, "tn": tn, "fn": fn, "precision": float(p_b), "recall": float(r_b), "f1": float(f1_b), "fpr": float(fpr), "pr_auc": pr_auc, "roc_auc": roc_auc},
    "scenario_report": classification_report(y_sc_true, y_sc_pred, target_names=sc_names, output_dict=True),
    "stage_report": classification_report(y_st_true, y_st_pred, labels=unique_stages, target_names=st_names, output_dict=True),
    "cm_binary": cm_bin.tolist(),
    "cm_scenario": cm_sc.tolist(),
    "cm_stage": cm_st.tolist(),
    "stage_labels": st_names,
}
(work_dir / "mixhead_hierarchical_test_metrics.json").write_text(json.dumps(metrics_out, indent=2))
traceback_out = {
    "arch_type": arch_type,
    "epoch": int(ckpt["epoch"]),
    "counts": {"fp": fp, "fn": fn, "scenario_errors_sampled": len(sc_err_trace), "stage_errors_sampled": len(st_err_trace)},
    "false_positives": fp_trace,
    "false_negatives": fn_trace,
    "scenario_errors": sc_err_trace,
    "stage_errors": st_err_trace,
}
(work_dir / "mixhead_hierarchical_error_traceback.json").write_text(json.dumps(traceback_out, indent=2, ensure_ascii=False))

def _plot_cm(cm, labels, title, path, is_bin=False, figsize=(6.8, 6.4), fsize=10):
    fig, ax = plt.subplots(figsize=figsize, dpi=180)
    ax.imshow(np.log1p(cm), cmap="Blues")
    n = len(labels)
    ax.set_xticks(range(n))
    ax.set_yticks(range(n))
    ax.set_xticklabels(labels, rotation=0 if is_bin else 30, ha="center" if is_bin else "right", fontsize=10 if is_bin else 9)
    ax.set_yticklabels(labels, fontsize=10 if is_bin else 9)
    ax.set_xlabel("Predicted Label", fontsize=12)
    ax.set_ylabel("Actual Label", fontsize=12)
    ax.set_title(title, fontsize=13, pad=12)
    tags = [["TN", "FP"], ["FN", "TP"]]
    for r in range(n):
        for c in range(n):
            v = int(cm[r, c])
            txt = f"{tags[r][c]} = {v:,}" if is_bin else (f"{v:,}" if v > 0 else "0")
            ax.text(
                c, r, txt, ha="center", va="center", color="black", fontsize=fsize,
                bbox=dict(boxstyle="round,pad=0.3" if is_bin else "round,pad=0.22", facecolor="#f2f4f7", edgecolor="#555555", linewidth=0.7, alpha=0.92) if (is_bin or v > 0) else None,
            )
    plt.tight_layout()
    plt.savefig(path, dpi=180, bbox_inches="tight")
    plt.show()
    plt.close(fig)

_plot_cm(cm_bin, ["BENIGN", "MALICIOUS"], "Confusion Matrix\\nHierarchical MixHead — OpTC Binary", work_dir / "cm_dl_optc_binary.png", is_bin=True, figsize=(5.6, 5.6), fsize=13)
_plot_cm(cm_sc, sc_names, "Confusion Matrix\\nHierarchical MixHead — OpTC Scenario", work_dir / "cm_dl_optc_scenario.png", figsize=(6.8, 6.4), fsize=10)
_plot_cm(cm_st, st_names, "Confusion Matrix\\nHierarchical MixHead — OpTC Stage", work_dir / "cm_dl_optc_stage.png", figsize=(9.5, 8.8), fsize=8)
print("Saved test metrics and 3 confusion matrices to", work_dir)
"""
        ),
    },
    {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": _lines(
            """# ── Cell 5: Hierarchical Cross-Line & Per-Line Head Attention Maps ─────────
import matplotlib.pyplot as plt
import seaborn as sns
import numpy as np

attn_batch = sample_cross_attn[0].numpy().mean(axis=0)  # (num_heads, 12, 12) for hierarchical
if attn_batch.shape[-1] == 12:
    token_labels = [
        "Inc-H1", "Inc-H2", "Inc-H3", "Inc-H4",
        "Par-H1", "Par-H2", "Par-H3", "Par-H4",
        "Cur-H1", "Cur-H2", "Cur-H3", "Cur-H4",
    ]
    fig, axes = plt.subplots(2, 2, figsize=(16, 13))
    for h, ax in enumerate(axes.ravel()):
        sns.heatmap(attn_batch[h], annot=False, cmap="viridis", xticklabels=token_labels, yticklabels=token_labels, ax=ax)
        ax.set_title(f"Cross-Line Attention Head {h + 1} (12 Line-Heads)", fontsize=12, fontweight="bold")
        ax.set_ylabel("Query Line-Head")
        ax.set_xlabel("Key Line-Head")
    plt.tight_layout()
    out_fig = work_dir / "mixhead_hierarchical_attention_maps.png"
    plt.savefig(out_fig, dpi=200)
    plt.show()
    print(f"Saved hierarchical attention map → {out_fig}")

    if sample_line_head_weights:
        lhw = sample_line_head_weights[0].numpy().mean(axis=0).reshape(3, 4)
        fig, ax = plt.subplots(figsize=(7, 4))
        sns.heatmap(lhw, annot=True, fmt=".3f", cmap="YlGnBu", xticklabels=["Head 1", "Head 2", "Head 3", "Head 4"], yticklabels=["Incoming", "Parent", "Current"], ax=ax)
        ax.set_title("Global Readout Weight per Line & Line-Head", fontsize=12, fontweight="bold")
        plt.tight_layout()
        plt.savefig(work_dir / "mixhead_line_head_weights.png", dpi=200)
        plt.show()
else:
    line_labels = ["Incoming", "Parent", "Current"]
    fig, axes = plt.subplots(1, 4, figsize=(20, 4.5))
    for h in range(4):
        sns.heatmap(attn_batch[h], annot=True, fmt=".3f", cmap="viridis", xticklabels=line_labels, yticklabels=line_labels, ax=axes[h])
        axes[h].set_title(f"Head {h + 1}", fontsize=11, fontweight="bold")
    plt.tight_layout()
    plt.savefig(work_dir / "mixhead_attention_maps.png", dpi=200)
    plt.show()
"""
        ),
    },
    {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": _lines(
            """# ── Cell 6: Incremental Learning (IL) Freeze Verification & Export ZIP ─────
import zipfile

print("=== INCREMENTAL LEARNING (IL) FREEZE VERIFICATION ===")
total_params = sum(p.numel() for p in model.parameters())
model.freeze_base_for_il()
trainable_params = sum(p.numel() for p in model.parameters() if p.requires_grad)
print(f"Trainable for new IL domain: {trainable_params:,} / {total_params:,} ({trainable_params / total_params * 100:.2f}%)")

zip_out = work_dir / "mixhead_hierarchical_results.zip"
bundle = [
    work_dir / "mixhead_hierarchical_t4x2_full.pt",
    work_dir / "mixhead_hierarchical_test_metrics.json",
    work_dir / "mixhead_hierarchical_error_traceback.json",
    work_dir / "cm_dl_optc_binary.png",
    work_dir / "cm_dl_optc_scenario.png",
    work_dir / "cm_dl_optc_stage.png",
    work_dir / "mixhead_hierarchical_attention_maps.png",
    work_dir / "mixhead_line_head_weights.png",
]
with zipfile.ZipFile(zip_out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
    for p in bundle:
        if p.is_file():
            zf.write(p, arcname=p.name)
print(f"Created Kaggle results bundle: {zip_out} ({zip_out.stat().st_size / (1024*1024):.2f} MB)")
"""
        ),
    },
]

notebook = {
    "cells": cells,
    "metadata": {
        "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
        "language_info": {
            "codemirror_mode": {"name": "ipython", "version": 3},
            "file_extension": ".py",
            "mimetype": "text/x-python",
            "name": "python",
            "nbconvert_exporter": "python",
            "pygments_lexer": "ipython3",
            "version": "3.12.3",
        },
    },
    "nbformat": 4,
    "nbformat_minor": 4,
}

with open(nb_path, "w", encoding="utf-8") as f:
    json.dump(notebook, f, indent=2)

print(f"Jupyter Notebook successfully created at: {nb_path} ({nb_path.stat().st_size:,} bytes)")
