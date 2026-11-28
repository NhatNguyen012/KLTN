#!/usr/bin/env python3
"""Local Multi-Task Domain-Incremental Host ML (`OpTC -> THEIA`) with 6 Confusion Matrices.

Loads the 3 OpTC Multi-Task LightGBM base models (`Binary`, `Scenario`, `MITRE Stage`) trained by
`ML/code/benchmark_ml_multilabel_vs_dl.py` and performs Continual Boosting via LightGBM Base-Margin
Residuals (`init_score = ALPHA * raw_base_margins`) + OpTC Experience Replay (`optc_replay_train.pt`):
  - Head 1: Binary Detection (Malicious vs Benign)
  - Head 2: Unified Scenario Attribution (`6` classes: OpTC 0..3 + THEIA 4..5)
  - Head 3: Unified MITRE Kill-Chain Stage (`13` active classes: OpTC 0..7,9 + THEIA 10..13)

Evaluates:
  - OpTC Test (`1,249,689` samples) BEFORE IL
  - THEIA Test (`113,629` samples) AFTER IL -> 3 Confusion Matrices
  - OpTC Test (`1,249,689` samples) AFTER IL -> 3 Confusion Matrices + Backward Transfer (`BWT`)

Outputs 6 styled Confusion Matrices (`cm_ml_theia_*.png`, `cm_ml_optc_after_il_*.png`),
error traceback JSON, metrics JSON, delta boosters, and `ml_theia_il_multitask_results.zip`
under `IL/dataset_4-THEIA/output/ml_il_multitask_results/`.
"""

from __future__ import annotations

import json
from pathlib import Path
import time
import zipfile

import lightgbm as lgb
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy import sparse
from scipy.special import logsumexp
from sklearn.metrics import (
    average_precision_score,
    classification_report,
    confusion_matrix,
    f1_score,
    precision_recall_fscore_support,
    roc_auc_score,
)
import torch

ROOT = Path("/mnt/SSD_Data/optc")
THEIA_DIR = ROOT / "IL/dataset_4-THEIA"
THEIA_SHARDS = THEIA_DIR / "output/dl_shards"
OPTC_EVAL_DIR = THEIA_DIR / "output/optc_il_eval"
OPTC_TEST_DIR = ROOT / "DL/code/output/dl_shards/test"
OPTC_MODELS_DIR = ROOT / "ML/code/output/multilabel_benchmark/models"
EXT_VOCAB_PATH = THEIA_SHARDS / "extended_dl_vocab.json"

OUT_DIR = THEIA_DIR / "output/ml_il_multitask_results"
OUT_DIR.mkdir(parents=True, exist_ok=True)

ALPHA = 0.8
N_JOBS = 12

UNIFIED_SCENARIO_NAMES = {
    0: "Benign",
    1: "OpTC_SC1_EmpireStaging",
    2: "OpTC_SC2_CustomEmpireLateral",
    3: "OpTC_SC3_MaliciousUpdate",
    4: "THEIA_NationState_Firefox_Drakon",
    5: "THEIA_BrowserExtension_MicroAPT",
}

UNIFIED_STAGE_NAMES = {
    0: "Benign",
    1: "OpTC_Execution",
    2: "OpTC_Defense_Evasion_Injection",
    3: "OpTC_Defense_Evasion_AMSI",
    4: "OpTC_Discovery",
    5: "OpTC_Credential_Access",
    6: "OpTC_Lateral_Movement",
    7: "OpTC_Persistence",
    9: "OpTC_Collection_Exfiltration",
    10: "THEIA_Initial_Compromise",
    11: "THEIA_Execution_PrivilegeEscalation",
    12: "THEIA_Discovery_Reconnaissance",
    13: "THEIA_C2_Exfiltration",
}

# Active Stage IDs ordered so OpTC classes occupy [0..8] and THEIA attack stages occupy [9..12].
UNIFIED_STAGE_ORDER = [0, 1, 2, 3, 4, 5, 6, 7, 9, 10, 11, 12, 13]
STAGE_ID_TO_DENSE = {sid: idx for idx, sid in enumerate(UNIFIED_STAGE_ORDER)}
DENSE_TO_STAGE_ID = {idx: sid for idx, sid in enumerate(UNIFIED_STAGE_ORDER)}


def sigmoid(x: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(x, -40.0, 40.0)))


def _plot_cm(
    cm: np.ndarray,
    labels: list[str],
    title: str,
    path: Path,
    is_bin: bool = False,
    figsize: tuple[float, float] = (6.8, 6.4),
    fsize: int = 10,
) -> None:
    fig, ax = plt.subplots(figsize=figsize, dpi=180)
    ax.imshow(np.log1p(cm), cmap="Blues")
    n = len(labels)
    ax.set_xticks(range(n))
    ax.set_yticks(range(n))
    ax.set_xticklabels(
        labels,
        rotation=0 if is_bin else 30,
        ha="center" if is_bin else "right",
        fontsize=10 if is_bin else 9,
    )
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
                c,
                r,
                txt,
                ha="center",
                va="center",
                color="black",
                fontsize=fsize,
                bbox=dict(
                    boxstyle="round,pad=0.3" if is_bin else "round,pad=0.22",
                    facecolor="#f2f4f7",
                    edgecolor="#555555",
                    linewidth=0.7,
                    alpha=0.92,
                )
                if (is_bin or v > 0)
                else None,
            )
    plt.tight_layout()
    plt.savefig(path, dpi=180, bbox_inches="tight")
    plt.close(fig)


def load_theia_split(split_name: str) -> list[dict]:
    out = []
    for sf in sorted((THEIA_SHARDS / split_name).glob("shard_*.pt")):
        for s in torch.load(sf, map_location="cpu", weights_only=False):
            sc = int(s["scenario_id"])
            st = int(s["stage_id"])
            out.append({
                **s,
                "is_malicious": int(s["is_malicious"]),
                "scenario_id": (sc + 3) if sc > 0 else 0,
                "stage_id": (st + 9) if st > 0 else 0,
                "is_optc": 0,
            })
    return out


def samples_to_dual_csr(
    samples: list[dict],
    n_base: int,
    n_ext: int,
) -> tuple[sparse.csr_matrix, sparse.csr_matrix, np.ndarray, np.ndarray, np.ndarray]:
    """Convert triplet samples into aligned OpTC Base CSR (`n_base`) and Extended CSR (`n_ext`)."""
    n = len(samples)
    y_bin = np.empty(n, dtype=np.int32)
    y_sc = np.empty(n, dtype=np.int32)
    y_st = np.empty(n, dtype=np.int32)

    base_indptr = np.empty(n + 1, dtype=np.int32)
    ext_indptr = np.empty(n + 1, dtype=np.int32)
    base_indptr[0] = 0
    ext_indptr[0] = 0
    base_cols: list[int] = []
    ext_cols: list[int] = []

    for i, item in enumerate(samples):
        y_bin[i] = int(item["is_malicious"])
        y_sc[i] = int(item["scenario_id"])
        y_st[i] = STAGE_ID_TO_DENSE[int(item["stage_id"])]
        seen = set()
        for k in ("incoming_ids", "parent_ids", "current_ids"):
            for tid in item[k]:
                if 3 <= tid < n_ext:
                    seen.add(tid)
        if seen:
            s_ext = sorted(seen)
            ext_cols.extend(s_ext)
            base_cols.extend(tid for tid in s_ext if tid < n_base)
        ext_indptr[i + 1] = len(ext_cols)
        base_indptr[i + 1] = len(base_cols)

    x_base = sparse.csr_matrix(
        (np.ones(len(base_cols), dtype=np.float32), np.asarray(base_cols, dtype=np.int32), base_indptr),
        shape=(n, n_base),
    )
    x_ext = sparse.csr_matrix(
        (np.ones(len(ext_cols), dtype=np.float32), np.asarray(ext_cols, dtype=np.int32), ext_indptr),
        shape=(n, n_ext),
    )
    return x_base, x_ext, y_bin, y_sc, y_st


def compute_expanded_init_scores(
    xb: sparse.csr_matrix,
    m_bin: lgb.Booster,
    m_sc: lgb.Booster,
    m_st: lgb.Booster,
    alpha: float = ALPHA,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Compute OpTC raw margins and expand Scenario (4->6) & Stage (9->13) via clipped log-softmax."""
    raw_bin = m_bin.predict(xb, raw_score=True, n_jobs=N_JOBS)
    raw_sc = m_sc.predict(xb, raw_score=True, n_jobs=N_JOBS)
    raw_st = m_st.predict(xb, raw_score=True, n_jobs=N_JOBS)

    sc_ls = np.clip(raw_sc - logsumexp(raw_sc, axis=1, keepdims=True), -8.0, 0.0)
    st_ls = np.clip(raw_st - logsumexp(raw_st, axis=1, keepdims=True), -8.0, 0.0)

    init_bin = alpha * raw_bin
    init_sc = alpha * np.hstack([sc_ls, np.full((len(sc_ls), 2), -5.0, dtype=np.float64)])
    init_st = alpha * np.hstack([st_ls, np.full((len(st_ls), 4), -5.0, dtype=np.float64)])
    return raw_bin, raw_sc, raw_st, init_bin, init_sc, init_st


def calibrate_threshold(y_true: np.ndarray, probs: np.ndarray, max_fpr: float = 0.01) -> tuple[float, float]:
    best_key = (-1.0, -1.0, -1.0)
    best_thr, best_f1 = 0.50, 0.0
    for thr in np.linspace(0.05, 0.95, 91):
        preds = (probs >= thr).astype(np.int32)
        fp = int(((preds == 1) & (y_true == 0)).sum())
        tn = int(((preds == 0) & (y_true == 0)).sum())
        fpr = fp / max(1, fp + tn)
        f1 = float(f1_score(y_true, preds, zero_division=0))
        if fpr <= max_fpr:
            key = (round(f1, 6), -fpr, -abs(float(thr) - 0.50))
            if key > best_key:
                best_key = key
                best_f1 = f1
                best_thr = float(thr)
    if best_key[0] < 0:
        for thr in np.linspace(0.05, 0.95, 91):
            f1 = float(f1_score(y_true, (probs >= thr).astype(np.int32), zero_division=0))
            if f1 > best_f1:
                best_f1 = f1
                best_thr = float(thr)
    return float(best_thr), float(best_f1)


def summarize_binary(y_true: np.ndarray, probs: np.ndarray, thr: float) -> dict:
    preds = (probs >= thr).astype(np.int32)
    tp = int(((preds == 1) & (y_true == 1)).sum())
    fp = int(((preds == 1) & (y_true == 0)).sum())
    tn = int(((preds == 0) & (y_true == 0)).sum())
    fn = int(((preds == 0) & (y_true == 1)).sum())
    p, r, f1, _ = precision_recall_fscore_support(y_true, preds, average="binary", zero_division=0)
    return {
        "threshold": float(thr),
        "tp": tp, "fp": fp, "tn": tn, "fn": fn,
        "precision": float(p), "recall": float(r), "f1": float(f1),
        "fpr": float(fp / max(1, fp + tn)),
        "pr_auc": float(average_precision_score(y_true, probs)),
        "roc_auc": float(roc_auc_score(y_true, probs)),
    }


def eval_optc_test(
    n_base: int,
    n_ext: int,
    m_bin: lgb.Booster,
    m_sc: lgb.Booster,
    m_st: lgb.Booster,
    d_bin: lgb.Booster | None = None,
    d_sc: lgb.Booster | None = None,
    d_st: lgb.Booster | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Evaluate all 125 OpTC test shards (`1,249,689` events) BEFORE or AFTER IL."""
    ys_b, ys_sc, ys_st = [], [], []
    ps_b, ps_sc, ps_st = [], [], []
    for sf in sorted(OPTC_TEST_DIR.glob("shard_*.pt")):
        samples = torch.load(sf, map_location="cpu", weights_only=False)
        xb, xe, yb, ysc, yst = samples_to_dual_csr(samples, n_base, n_ext)
        raw_bin, raw_sc, raw_st, init_bin, init_sc, init_st = compute_expanded_init_scores(xb, m_bin, m_sc, m_st)
        if d_bin is None:
            prob_b = sigmoid(raw_bin)
            pred_sc = raw_sc.argmax(axis=1)
            pred_st = np.array([UNIFIED_STAGE_ORDER[int(k)] for k in raw_st.argmax(axis=1)], dtype=np.int32)
        else:
            prob_b = sigmoid(init_bin + d_bin.predict(xe, raw_score=True, n_jobs=N_JOBS))
            pred_sc = (init_sc + d_sc.predict(xe, raw_score=True, n_jobs=N_JOBS)).argmax(axis=1)
            pred_st_d = (init_st + d_st.predict(xe, raw_score=True, n_jobs=N_JOBS)).argmax(axis=1)
            pred_st = np.array([DENSE_TO_STAGE_ID[int(k)] for k in pred_st_d], dtype=np.int32)
        ys_b.append(yb)
        ys_sc.append(ysc)
        ys_st.append(np.array([DENSE_TO_STAGE_ID[int(k)] for k in yst], dtype=np.int32))
        ps_b.append(prob_b)
        ps_sc.append(pred_sc)
        ps_st.append(pred_st)
    return (
        np.concatenate(ys_b), np.concatenate(ps_b),
        np.concatenate(ys_sc), np.concatenate(ps_sc),
        np.concatenate(ys_st), np.concatenate(ps_st),
    )


def main() -> None:
    t0 = time.time()
    print("[1/6] Loading OpTC Base Multi-Task LightGBM models & metadata...", flush=True)
    meta = json.loads((OPTC_MODELS_DIR / "ml_optc_meta.json").read_text(encoding="utf-8"))
    n_base = int(meta["vocab_size"])
    optc_st_classes = [int(x) for x in meta["st_classes"]]
    assert optc_st_classes == [0, 1, 2, 3, 4, 5, 6, 7, 9], f"Unexpected OpTC stage list: {optc_st_classes}"

    m_optc_bin = lgb.Booster(model_file=str(OPTC_MODELS_DIR / "ml_optc_binary.txt"))
    m_optc_sc = lgb.Booster(model_file=str(OPTC_MODELS_DIR / "ml_optc_scenario.txt"))
    m_optc_st = lgb.Booster(model_file=str(OPTC_MODELS_DIR / "ml_optc_stage.txt"))

    ext_vocab = json.loads(EXT_VOCAB_PATH.read_text(encoding="utf-8"))
    n_ext = len(ext_vocab)
    id2tok = {int(v): str(k) for k, v in ext_vocab.items()}

    print("[2/6] Loading THEIA splits + OpTC Experience Replay/Val...", flush=True)
    theia_train = load_theia_split("train")
    theia_val = load_theia_split("val")
    theia_test = load_theia_split("test")
    optc_replay = [{**s, "is_optc": 1} for s in torch.load(OPTC_EVAL_DIR / "optc_replay_train.pt", map_location="cpu", weights_only=False)]
    optc_val = [{**s, "is_optc": 1} for s in torch.load(OPTC_EVAL_DIR / "optc_val_eval.pt", map_location="cpu", weights_only=False)]
    print(f"  THEIA: train={len(theia_train):,} val={len(theia_val):,} test={len(theia_test):,} | OpTC replay={len(optc_replay):,} val={len(optc_val):,}", flush=True)

    train_all = theia_train + optc_replay
    val_all = theia_val + optc_val

    xb_tr, xe_tr, yb_tr, ysc_tr, yst_tr = samples_to_dual_csr(train_all, n_base, n_ext)
    xb_va, xe_va, yb_va, ysc_va, yst_va = samples_to_dual_csr(val_all, n_base, n_ext)
    xb_tv, xe_tv, yb_tv, ysc_tv, yst_tv = samples_to_dual_csr(theia_val, n_base, n_ext)
    xb_ov, xe_ov, yb_ov, ysc_ov, yst_ov = samples_to_dual_csr(optc_val, n_base, n_ext)
    xb_te, xe_te, yb_te, ysc_te, yst_te = samples_to_dual_csr(theia_test, n_base, n_ext)

    print("[3/6] Computing OpTC Base Margins & verifying Before-IL OpTC baseline (1.25M Test)...", flush=True)
    _, _, _, init_b_tr, init_sc_tr, init_st_tr = compute_expanded_init_scores(xb_tr, m_optc_bin, m_optc_sc, m_optc_st)
    _, _, _, init_b_va, init_sc_va, init_st_va = compute_expanded_init_scores(xb_va, m_optc_bin, m_optc_sc, m_optc_st)
    _, _, _, init_b_tv, init_sc_tv, init_st_tv = compute_expanded_init_scores(xb_tv, m_optc_bin, m_optc_sc, m_optc_st)
    _, _, _, init_b_ov, init_sc_ov, init_st_ov = compute_expanded_init_scores(xb_ov, m_optc_bin, m_optc_sc, m_optc_st)
    _, _, _, init_b_te, init_sc_te, init_st_te = compute_expanded_init_scores(xb_te, m_optc_bin, m_optc_sc, m_optc_st)

    yb_op, pb_op_before, ysc_op, psc_op_before, yst_op, pst_op_before = eval_optc_test(
        n_base, n_ext, m_optc_bin, m_optc_sc, m_optc_st
    )
    optc_before_050 = summarize_binary(yb_op, pb_op_before, 0.50)
    optc_before_val = summarize_binary(yb_op, pb_op_before, float(meta["val_calibrated_thr"]))
    optc_before_sc_f1 = float(f1_score(ysc_op, psc_op_before, labels=[0, 1, 2, 3], average="macro", zero_division=0))
    optc_before_st_f1 = float(f1_score(yst_op, pst_op_before, labels=optc_st_classes, average="macro", zero_division=0))
    print(
        f"  [OpTC BEFORE IL] BinF1@0.50={optc_before_050['f1']:.4f} | "
        f"BinF1@val={optc_before_val['f1']:.4f} | ScF1={optc_before_sc_f1:.4f} | StF1={optc_before_st_f1:.4f}",
        flush=True,
    )

    print("[4/6] Training 3 Continual Residual LightGBM Boosters (Binary, Unified 6-Scenario, Unified 13-Stage)...", flush=True)
    common_params = {
        "boosting_type": "gbdt",
        "num_leaves": 31,
        "learning_rate": 0.05,
        "feature_fraction": 0.8,
        "bagging_fraction": 0.8,
        "bagging_freq": 1,
        "min_child_samples": 20,
        "n_jobs": N_JOBS,
        "verbose": -1,
        "seed": 42,
    }
    d_bin = lgb.train(
        {**common_params, "objective": "binary", "metric": "binary_logloss"},
        lgb.Dataset(xe_tr, label=yb_tr, init_score=init_b_tr),
        num_boost_round=250,
        valid_sets=[lgb.Dataset(xe_va, label=yb_va, init_score=init_b_va)],
        callbacks=[lgb.early_stopping(25, verbose=False)],
    )
    w_tr = np.ones(len(yst_tr), dtype=np.float32)
    w_tr[len(theia_train):] = float(len(theia_train)) / max(1, len(optc_replay))
    w_va = np.ones(len(yst_va), dtype=np.float32)
    w_va[len(theia_val):] = float(len(theia_val)) / max(1, len(optc_val))

    mc_il_params = {**common_params, "learning_rate": 0.08, "lambda_l2": 2.0}
    d_sc = lgb.train(
        {**mc_il_params, "objective": "multiclass", "num_class": 6, "metric": "multi_logloss"},
        lgb.Dataset(xe_tr, label=ysc_tr, init_score=init_sc_tr, weight=w_tr),
        num_boost_round=220,
        valid_sets=[lgb.Dataset(xe_va, label=ysc_va, init_score=init_sc_va, weight=w_va)],
        callbacks=[lgb.early_stopping(25, verbose=False)],
    )
    d_st = lgb.train(
        {**mc_il_params, "objective": "multiclass", "num_class": len(UNIFIED_STAGE_ORDER), "metric": "multi_logloss"},
        lgb.Dataset(xe_tr, label=yst_tr, init_score=init_st_tr, weight=w_tr),
        num_boost_round=220,
        valid_sets=[lgb.Dataset(xe_va, label=yst_va, init_score=init_st_va, weight=w_va)],
        callbacks=[lgb.early_stopping(25, verbose=False)],
    )
    d_bin.save_model(str(OUT_DIR / "ml_il_delta_binary.txt"))
    d_sc.save_model(str(OUT_DIR / "ml_il_delta_scenario.txt"))
    d_st.save_model(str(OUT_DIR / "ml_il_delta_stage.txt"))
    print(f"  Best iterations: bin={d_bin.best_iteration}, sc={d_sc.best_iteration}, st={d_st.best_iteration}", flush=True)

    print("[5/6] Evaluating THEIA Test (113,629) & Full OpTC Test (1,249,689) AFTER IL...", flush=True)
    prob_tv = sigmoid(init_b_tv + d_bin.predict(xe_tv, raw_score=True, n_jobs=N_JOBS))
    prob_ov = sigmoid(init_b_ov + d_bin.predict(xe_ov, raw_score=True, n_jobs=N_JOBS))
    thr_theia, _ = calibrate_threshold(yb_tv, prob_tv, max_fpr=0.01)
    thr_optc_il, _ = calibrate_threshold(yb_ov, prob_ov, max_fpr=0.01)

    # Evaluation 1: THEIA Test
    prob_th = sigmoid(init_b_te + d_bin.predict(xe_te, raw_score=True, n_jobs=N_JOBS))
    pred_bin_th = (prob_th >= thr_theia).astype(np.int32)
    pred_sc_th = (init_sc_te + d_sc.predict(xe_te, raw_score=True, n_jobs=N_JOBS)).argmax(axis=1)
    pred_st_th_d = (init_st_te + d_st.predict(xe_te, raw_score=True, n_jobs=N_JOBS)).argmax(axis=1)
    pred_st_th = np.array([DENSE_TO_STAGE_ID[int(k)] for k in pred_st_th_d], dtype=np.int32)
    true_st_th = np.array([DENSE_TO_STAGE_ID[int(k)] for k in yst_te], dtype=np.int32)

    theia_bin_res = summarize_binary(yb_te, prob_th, thr_theia)
    th_sc_labels = [0, 4, 5] if all(int(p) in (0, 4, 5) for p in pred_sc_th) else sorted({0, 4, 5} | set(pred_sc_th.tolist()))
    th_st_labels = [0, 10, 11, 12, 13] if all(int(p) in (0, 10, 11, 12, 13) for p in pred_st_th) else sorted({0, 10, 11, 12, 13} | set(pred_st_th.tolist()))
    th_sc_rep = classification_report(ysc_te, pred_sc_th, labels=[0, 4, 5], target_names=[UNIFIED_SCENARIO_NAMES[i] for i in [0, 4, 5]], output_dict=True, zero_division=0)
    th_st_rep = classification_report(true_st_th, pred_st_th, labels=[0, 10, 11, 12, 13], target_names=[UNIFIED_STAGE_NAMES[i] for i in [0, 10, 11, 12, 13]], output_dict=True, zero_division=0)

    # Evaluation 2: OpTC Test After IL
    yb_op2, pb_op_after, ysc_op2, psc_op_after, yst_op2, pst_op_after = eval_optc_test(
        n_base, n_ext, m_optc_bin, m_optc_sc, m_optc_st, d_bin, d_sc, d_st
    )
    optc_after_050 = summarize_binary(yb_op2, pb_op_after, 0.50)
    optc_after_val = summarize_binary(yb_op2, pb_op_after, thr_optc_il)
    op_sc_labels = [0, 1, 2, 3] if all(int(p) in (0, 1, 2, 3) for p in psc_op_after) else sorted({0, 1, 2, 3} | set(psc_op_after.tolist()))
    op_st_labels = sorted(set(yst_op2.tolist()) | (set() if all(int(p) in optc_st_classes for p in pst_op_after) else set(pst_op_after.tolist())))
    optc_after_sc_f1 = float(f1_score(ysc_op2, psc_op_after, labels=[0, 1, 2, 3], average="macro", zero_division=0))
    optc_after_st_f1 = float(f1_score(yst_op2, pst_op_after, labels=optc_st_classes, average="macro", zero_division=0))
    op_sc_rep = classification_report(ysc_op2, psc_op_after, labels=[0, 1, 2, 3], target_names=[UNIFIED_SCENARIO_NAMES[i] for i in [0, 1, 2, 3]], output_dict=True, zero_division=0)
    op_st_rep = classification_report(yst_op2, pst_op_after, labels=optc_st_classes, target_names=[UNIFIED_STAGE_NAMES[i] for i in optc_st_classes], output_dict=True, zero_division=0)

    bwt = {
        "binary_f1_at_050": float(optc_after_050["f1"] - optc_before_050["f1"]),
        "binary_f1_at_val": float(optc_after_val["f1"] - optc_before_val["f1"]),
        "scenario_macro_f1": float(optc_after_sc_f1 - optc_before_sc_f1),
        "stage_macro_f1": float(optc_after_st_f1 - optc_before_st_f1),
    }
    print(f"  [THEIA AFTER IL] BinF1={theia_bin_res['f1']:.4f} (thr={thr_theia:.3f}) | ScF1={th_sc_rep['macro avg']['f1-score']:.4f} | StF1={th_st_rep['macro avg']['f1-score']:.4f}", flush=True)
    print(f"  [OpTC  AFTER IL] BinF1@val={optc_after_val['f1']:.4f} (thr={thr_optc_il:.3f}) | ScF1={optc_after_sc_f1:.4f} (BWT={bwt['scenario_macro_f1']:+.4f}) | StF1={optc_after_st_f1:.4f} (BWT={bwt['stage_macro_f1']:+.4f})", flush=True)

    print("[6/6] Exporting 6 Confusion Matrices, forensic traceback JSON, metrics, and ZIP...", flush=True)
    cm_th_bin = confusion_matrix(yb_te, pred_bin_th, labels=[0, 1])
    cm_th_sc = confusion_matrix(ysc_te, pred_sc_th, labels=th_sc_labels)
    cm_th_st = confusion_matrix(true_st_th, pred_st_th, labels=th_st_labels)

    pred_bin_op_after = (pb_op_after >= thr_optc_il).astype(np.int32)
    cm_op_bin = confusion_matrix(yb_op2, pred_bin_op_after, labels=[0, 1])
    cm_op_sc = confusion_matrix(ysc_op2, psc_op_after, labels=op_sc_labels)
    cm_op_st = confusion_matrix(yst_op2, pst_op_after, labels=op_st_labels)

    _plot_cm(cm_th_bin, ["BENIGN", "MALICIOUS"], "Confusion Matrix\nLightGBM Continual IL — THEIA Binary", OUT_DIR / "cm_ml_theia_binary.png", is_bin=True, figsize=(5.6, 5.6), fsize=13)
    _plot_cm(cm_th_sc, [UNIFIED_SCENARIO_NAMES[i] for i in th_sc_labels], "Confusion Matrix\nLightGBM Continual IL — THEIA Scenario", OUT_DIR / "cm_ml_theia_scenario.png", figsize=(6.8, 6.4), fsize=10)
    _plot_cm(cm_th_st, [UNIFIED_STAGE_NAMES[i] for i in th_st_labels], "Confusion Matrix\nLightGBM Continual IL — THEIA Stage", OUT_DIR / "cm_ml_theia_stage.png", figsize=(7.6, 7.0), fsize=9)

    _plot_cm(cm_op_bin, ["BENIGN", "MALICIOUS"], "Confusion Matrix\nLightGBM Continual IL — OpTC Binary (After IL)", OUT_DIR / "cm_ml_optc_after_il_binary.png", is_bin=True, figsize=(5.6, 5.6), fsize=13)
    _plot_cm(cm_op_sc, [UNIFIED_SCENARIO_NAMES[i] for i in op_sc_labels], "Confusion Matrix\nLightGBM Continual IL — OpTC Scenario (After IL)", OUT_DIR / "cm_ml_optc_after_il_scenario.png", figsize=(6.8, 6.4), fsize=10)
    _plot_cm(cm_op_st, [UNIFIED_STAGE_NAMES[i].replace("OpTC_", "") for i in op_st_labels], "Confusion Matrix\nLightGBM Continual IL — OpTC Stage (After IL)", OUT_DIR / "cm_ml_optc_after_il_stage.png", figsize=(9.5, 8.8), fsize=8)

    # Error Traceback on THEIA Test
    def _dec(ids):
        return [id2tok.get(int(t), f"<id:{t}>") for t in (ids or [])]

    def _trace_rec(idx: int, err_kind: str) -> dict:
        s = theia_test[idx]
        return {
            "test_index": int(idx),
            "error_type": err_kind,
            "event_uuid": s.get("event_uuid", ""),
            "true_binary": int(yb_te[idx]),
            "pred_binary": int(pred_bin_th[idx]),
            "pred_prob": round(float(prob_th[idx]), 6),
            "true_scenario": UNIFIED_SCENARIO_NAMES.get(int(ysc_te[idx]), str(ysc_te[idx])),
            "pred_scenario": UNIFIED_SCENARIO_NAMES.get(int(pred_sc_th[idx]), str(pred_sc_th[idx])),
            "true_stage": UNIFIED_STAGE_NAMES.get(int(true_st_th[idx]), str(true_st_th[idx])),
            "pred_stage": UNIFIED_STAGE_NAMES.get(int(pred_st_th[idx]), str(pred_st_th[idx])),
            "E_incoming": _dec(s.get("incoming_ids")),
            "E_parent": _dec(s.get("parent_ids")),
            "E_current": _dec(s.get("current_ids")),
        }

    fp_list, fn_list, sc_errs, st_errs = [], [], [], []
    for i in range(len(theia_test)):
        if pred_bin_th[i] == 1 and yb_te[i] == 0 and len(fp_list) < 250:
            fp_list.append(_trace_rec(i, "FP"))
        if pred_bin_th[i] == 0 and yb_te[i] == 1 and len(fn_list) < 250:
            fn_list.append(_trace_rec(i, "FN"))
        if pred_sc_th[i] != ysc_te[i] and len(sc_errs) < 250:
            sc_errs.append(_trace_rec(i, "SCENARIO_ERR"))
        if pred_st_th[i] != true_st_th[i] and len(st_errs) < 250:
            st_errs.append(_trace_rec(i, "STAGE_ERR"))

    (OUT_DIR / "ml_theia_il_multitask_error_traceback.json").write_text(
        json.dumps({
            "threshold_theia": thr_theia,
            "counts": {
                "fp_total": int(theia_bin_res["fp"]),
                "fn_total": int(theia_bin_res["fn"]),
                "scenario_err_sampled": len(sc_errs),
                "stage_err_sampled": len(st_errs),
            },
            "false_positives": fp_list,
            "false_negatives": fn_list,
            "scenario_errors": sc_errs,
            "stage_errors": st_errs,
        }, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    metrics = {
        "model": "LightGBM Multi-Task Continual Boosting (Base-Margin Residual alpha=0.8 + OpTC Experience Replay)",
        "elapsed_s": round(time.time() - t0, 2),
        "best_iterations": {"binary": int(d_bin.best_iteration), "scenario": int(d_sc.best_iteration), "stage": int(d_st.best_iteration)},
        "theia_after_il": {
            "threshold_val_calibrated": thr_theia,
            "binary": theia_bin_res,
            "scenario_macro_f1": float(th_sc_rep["macro avg"]["f1-score"]),
            "stage_macro_f1": float(th_st_rep["macro avg"]["f1-score"]),
            "scenario_report": th_sc_rep,
            "stage_report": th_st_rep,
            "confusion_matrix_binary": cm_th_bin.tolist(),
            "confusion_matrix_scenario": cm_th_sc.tolist(),
            "confusion_matrix_stage": cm_th_st.tolist(),
        },
        "optc_backward_transfer": {
            "before_il": {
                "at_050": optc_before_050,
                "at_val": optc_before_val,
                "scenario_macro_f1": optc_before_sc_f1,
                "stage_macro_f1": optc_before_st_f1,
            },
            "after_il": {
                "threshold_val_calibrated": thr_optc_il,
                "at_050": optc_after_050,
                "at_val": optc_after_val,
                "scenario_macro_f1": optc_after_sc_f1,
                "stage_macro_f1": optc_after_st_f1,
                "scenario_report": op_sc_rep,
                "stage_report": op_st_rep,
                "confusion_matrix_binary": cm_op_bin.tolist(),
                "confusion_matrix_scenario": cm_op_sc.tolist(),
                "confusion_matrix_stage": cm_op_st.tolist(),
            },
            "bwt": bwt,
        },
    }
    (OUT_DIR / "ml_theia_il_multitask_metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")

    zip_path = OUT_DIR / "ml_theia_il_multitask_results.zip"
    bundle = [
        OUT_DIR / "ml_il_delta_binary.txt",
        OUT_DIR / "ml_il_delta_scenario.txt",
        OUT_DIR / "ml_il_delta_stage.txt",
        OUT_DIR / "ml_theia_il_multitask_metrics.json",
        OUT_DIR / "ml_theia_il_multitask_error_traceback.json",
        OUT_DIR / "cm_ml_theia_binary.png",
        OUT_DIR / "cm_ml_theia_scenario.png",
        OUT_DIR / "cm_ml_theia_stage.png",
        OUT_DIR / "cm_ml_optc_after_il_binary.png",
        OUT_DIR / "cm_ml_optc_after_il_scenario.png",
        OUT_DIR / "cm_ml_optc_after_il_stage.png",
    ]
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for fp in bundle:
            if fp.is_file():
                zf.write(fp, arcname=fp.name)
    print(f"DONE: Saved 6 Confusion Matrices & bundle -> {zip_path} ({zip_path.stat().st_size / (1024*1024):.2f} MB)", flush=True)


if __name__ == "__main__":
    main()
