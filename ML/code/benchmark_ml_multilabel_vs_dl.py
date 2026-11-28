#!/usr/bin/env python3
"""Benchmark Host ML (LightGBM Multi-Label OvR & Multi-Class) vs DL (Mix-Head Multi-Task).

Evaluates LightGBM on the exact same 3 tasks (Binary + Scenario + MITRE Stage) and
Multi-Label binary indicator matrix on both DARPA OpTC (1.25M full Test) and
DARPA TC E3 THEIA (114.6k full Test), exposing:
  - Per-head Macro-F1 / Weighted-F1 / Rare-stage F1
  - Multi-Label Exact-Match Accuracy & Micro/Macro F1
  - Cross-head label consistency violations (impossible in joint softmax or structured decoding)
  - Model footprint (number of separate ensembles, total trees, training time)
  - Forensic error traceback JSON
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
OPTC_SHARDS = ROOT / "DL/code/output/dl_shards"
THEIA_SHARDS = ROOT / "IL/dataset_4-THEIA/output/dl_shards"
OPTC_VAL_BUNDLE = ROOT / "IL/dataset_4-THEIA/output/optc_il_eval/optc_val_eval.pt"
OUT_DIR = ROOT / "ML/code/output/multilabel_benchmark"
OUT_DIR.mkdir(parents=True, exist_ok=True)

N_JOBS = 12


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


def _calibrate_threshold(y_true: np.ndarray, probs: np.ndarray, max_fpr: float = 0.01) -> float:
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
    return float(best_thr)


def samples_to_csr_multitask(samples: list[dict], vocab_size: int) -> tuple[sparse.csr_matrix, np.ndarray, np.ndarray, np.ndarray]:
    n = len(samples)
    y_bin = np.empty(n, dtype=np.int32)
    y_sc = np.empty(n, dtype=np.int32)
    y_st = np.empty(n, dtype=np.int32)
    indptr = np.empty(n + 1, dtype=np.int32)
    indptr[0] = 0
    cols: list[int] = []

    for i, item in enumerate(samples):
        y_bin[i] = int(item["is_malicious"])
        y_sc[i] = int(item["scenario_id"])
        y_st[i] = int(item["stage_id"])
        seen = set()
        for k in ("incoming_ids", "parent_ids", "current_ids"):
            for tid in item[k]:
                if tid >= 3 and tid < vocab_size:
                    seen.add(tid)
        if seen:
            cols.extend(sorted(seen))
        indptr[i + 1] = len(cols)

    x = sparse.csr_matrix(
        (np.ones(len(cols), dtype=np.float32), np.asarray(cols, dtype=np.int32), indptr),
        shape=(n, vocab_size),
    )
    return x, y_bin, y_sc, y_st


def load_theia_splits() -> tuple[list[dict], list[dict], list[dict], int, dict[int, str]]:
    vocab = json.loads((THEIA_SHARDS / "extended_dl_vocab.json").read_text(encoding="utf-8"))
    id2tok = {int(v): str(k) for k, v in vocab.items()}

    def _load(sub: str) -> list[dict]:
        out = []
        for p in sorted((THEIA_SHARDS / sub).glob("shard_*.pt")):
            out.extend(torch.load(p, map_location="cpu", weights_only=False))
        return out

    return _load("train"), _load("val"), _load("test"), len(vocab), id2tok


def load_optc_splits(max_benign_train: int = 300_000) -> tuple[list[dict], list[dict], list[dict], int, dict[int, str]]:
    manifest = json.loads((OPTC_SHARDS / "split_manifest.json").read_text(encoding="utf-8"))
    vocab_size = int(manifest["vocab"]["vocab_size"])
    raw_v = json.loads((ROOT / "DL/code/output/dl_vocab.json").read_text(encoding="utf-8"))
    id2tok = {int(v) + 3: str(k) for k, v in raw_v.items()}
    id2tok.update({0: "<pad>", 1: "<unk>", 2: "<none>"})

    split_map = manifest.get("split") or manifest["split_summary"]
    train_pos, train_neg = [], []
    ben_stride = max(1, 6_040_000 // max_benign_train)
    seen_neg = 0
    for rel in split_map["train"]["shards"]:
        items = torch.load(OPTC_SHARDS / rel, map_location="cpu", weights_only=False)
        for it in items:
            if it["is_malicious"]:
                train_pos.append(it)
            else:
                if seen_neg % ben_stride == 0 and len(train_neg) < max_benign_train:
                    train_neg.append(it)
                seen_neg += 1
    rng = np.random.default_rng(42)
    train_all = train_pos + train_neg
    idx_perm = rng.permutation(len(train_all))
    train_samples = [train_all[i] for i in idx_perm]

    val_samples = torch.load(OPTC_VAL_BUNDLE, map_location="cpu", weights_only=False)
    test_samples = []
    for rel in split_map["test"]["shards"]:
        test_samples.extend(torch.load(OPTC_SHARDS / rel, map_location="cpu", weights_only=False))

    return train_samples, val_samples, test_samples, vocab_size, id2tok


def run_domain_benchmark(
    name: str,
    train_s: list[dict],
    val_s: list[dict],
    test_s: list[dict],
    vocab_size: int,
    sc_names: dict[int, str],
    st_names: dict[int, str],
    id2tok: dict[int, str],
) -> dict:
    t_start = time.time()
    print(f"\n================ {name} BENCHMARK ================", flush=True)
    print(f"  train={len(train_s):,}  val={len(val_s):,}  test={len(test_s):,}  vocab={vocab_size:,}", flush=True)

    x_tr, yb_tr, ysc_tr, yst_tr = samples_to_csr_multitask(train_s, vocab_size)
    x_va, yb_va, ysc_va, yst_va = samples_to_csr_multitask(val_s, vocab_size)
    x_te, yb_te, ysc_te, yst_te = samples_to_csr_multitask(test_s, vocab_size)

    sc_classes = sorted(set(ysc_tr.tolist()) | set(ysc_te.tolist()))
    st_classes = sorted(set(yst_tr.tolist()) | set(yst_te.tolist()))
    sc_to_dense = {c: i for i, c in enumerate(sc_classes)}
    st_to_dense = {c: i for i, c in enumerate(st_classes)}

    ysc_tr_d = np.array([sc_to_dense[c] for c in ysc_tr], dtype=np.int32)
    ysc_va_d = np.array([sc_to_dense[c] for c in ysc_va], dtype=np.int32)
    ysc_te_d = np.array([sc_to_dense[c] for c in ysc_te], dtype=np.int32)

    yst_tr_d = np.array([st_to_dense[c] for c in yst_tr], dtype=np.int32)
    yst_va_d = np.array([st_to_dense[c] for c in yst_va], dtype=np.int32)
    yst_te_d = np.array([st_to_dense[c] for c in yst_te], dtype=np.int32)

    # ── 1. Multi-Class Separate LightGBM Models (1 Binary + 1 Scenario + 1 Stage = 3 models) ──
    mc_params_bin = dict(
        objective="binary", metric="binary_logloss", num_leaves=31, learning_rate=0.05,
        feature_fraction=0.8, bagging_fraction=0.8, bagging_freq=1, n_jobs=N_JOBS, verbose=-1, seed=42,
    )
    mc_params_sc = dict(
        objective="multiclass", num_class=len(sc_classes), metric="multi_logloss", num_leaves=31, learning_rate=0.05,
        feature_fraction=0.8, bagging_fraction=0.8, bagging_freq=1, n_jobs=N_JOBS, verbose=-1, seed=42,
    )
    mc_params_st = dict(
        objective="multiclass", num_class=len(st_classes), metric="multi_logloss", num_leaves=31, learning_rate=0.05,
        feature_fraction=0.8, bagging_fraction=0.8, bagging_freq=1, n_jobs=N_JOBS, verbose=-1, seed=42,
    )

    t0 = time.time()
    m_bin = lgb.train(
        mc_params_bin,
        lgb.Dataset(x_tr, label=yb_tr),
        num_boost_round=150,
        valid_sets=[lgb.Dataset(x_va, label=yb_va)],
        callbacks=[lgb.early_stopping(20, verbose=False)],
    )
    m_sc = lgb.train(
        mc_params_sc,
        lgb.Dataset(x_tr, label=ysc_tr_d),
        num_boost_round=150,
        valid_sets=[lgb.Dataset(x_va, label=ysc_va_d)],
        callbacks=[lgb.early_stopping(20, verbose=False)],
    )
    m_st = lgb.train(
        mc_params_st,
        lgb.Dataset(x_tr, label=yst_tr_d),
        num_boost_round=150,
        valid_sets=[lgb.Dataset(x_va, label=yst_va_d)],
        callbacks=[lgb.early_stopping(20, verbose=False)],
    )
    mc_train_s = round(time.time() - t0, 2)

    pb_va = m_bin.predict(x_va, n_jobs=N_JOBS)
    thr_val = _calibrate_threshold(yb_va, pb_va, max_fpr=0.01)

    pb_mc = m_bin.predict(x_te, n_jobs=N_JOBS)
    pred_bin_mc = (pb_mc >= 0.5).astype(np.int32)
    pred_bin_cal = (pb_mc >= thr_val).astype(np.int32)
    pred_sc_mc = m_sc.predict(x_te, n_jobs=N_JOBS).argmax(axis=-1)
    pred_st_mc = m_st.predict(x_te, n_jobs=N_JOBS).argmax(axis=-1)

    p_b, r_b, f1_b, _ = precision_recall_fscore_support(yb_te, pred_bin_mc, average="binary", zero_division=0)
    p_c, r_c, f1_c, _ = precision_recall_fscore_support(yb_te, pred_bin_cal, average="binary", zero_division=0)
    pr_auc_b = float(average_precision_score(yb_te, pb_mc))
    roc_auc_b = float(roc_auc_score(yb_te, pb_mc))
    sc_rep = classification_report(
        ysc_te_d, pred_sc_mc,
        labels=list(range(len(sc_classes))),
        target_names=[sc_names[c] for c in sc_classes],
        output_dict=True, zero_division=0,
    )
    st_rep = classification_report(
        yst_te_d, pred_st_mc,
        labels=list(range(len(st_classes))),
        target_names=[st_names[c] for c in st_classes],
        output_dict=True, zero_division=0,
    )
    # Cross-model contradiction rate (e.g. Binary says Attack while Stage says Benign, or vice versa)
    mc_contradictions = int(((pred_bin_mc == 1) & (pred_st_mc == 0)).sum() + ((pred_bin_mc == 0) & (pred_st_mc != 0)).sum())
    mc_exact_joint = float(((pred_bin_mc == yb_te) & (pred_sc_mc == ysc_te_d) & (pred_st_mc == yst_te_d)).mean())

    # Audit Seen vs. Unseen triplets on Test attacks
    train_atk_keys = {
        (tuple(s["incoming_ids"]), tuple(s["parent_ids"]), tuple(s["current_ids"]))
        for s in train_s if int(s["is_malicious"]) == 1
    }
    seen_pos = [
        i for i, s in enumerate(test_s)
        if int(s["is_malicious"]) == 1 and (tuple(s["incoming_ids"]), tuple(s["parent_ids"]), tuple(s["current_ids"])) in train_atk_keys
    ]
    unseen_pos = [
        i for i, s in enumerate(test_s)
        if int(s["is_malicious"]) == 1 and (tuple(s["incoming_ids"]), tuple(s["parent_ids"]), tuple(s["current_ids"])) not in train_atk_keys
    ]
    seen_unseen_audit = {
        "train_unique_attack_triplets": len(train_atk_keys),
        "test_attack_seen_in_train": len(seen_pos),
        "test_attack_unseen_in_train": len(unseen_pos),
        "seen_binary_recall": round(float(pred_bin_mc[seen_pos].mean()), 6) if seen_pos else 0.0,
        "unseen_binary_recall": round(float(pred_bin_mc[unseen_pos].mean()), 6) if unseen_pos else 0.0,
        "seen_stage_acc": round(float((pred_st_mc[seen_pos] == yst_te_d[seen_pos]).mean()), 6) if seen_pos else 0.0,
        "unseen_stage_acc": round(float((pred_st_mc[unseen_pos] == yst_te_d[unseen_pos]).mean()), 6) if unseen_pos else 0.0,
    }

    # ── 2. True Multi-Label One-vs-Rest LightGBM (1 binary ensemble per label independently) ──
    # Multi-label matrix: [is_malicious] + [one-hot scenarios] + [one-hot stages]
    label_names = ["Binary_Malicious"] + [f"Sc_{sc_names[c]}" for c in sc_classes] + [f"St_{st_names[c]}" for c in st_classes]
    y_ml_tr = np.zeros((len(train_s), len(label_names)), dtype=np.int32)
    y_ml_va = np.zeros((len(val_s), len(label_names)), dtype=np.int32)
    y_ml_te = np.zeros((len(test_s), len(label_names)), dtype=np.int32)

    for arr, yb, ysc, yst in [
        (y_ml_tr, yb_tr, ysc_tr_d, yst_tr_d),
        (y_ml_va, yb_va, ysc_va_d, yst_va_d),
        (y_ml_te, yb_te, ysc_te_d, yst_te_d),
    ]:
        arr[:, 0] = yb
        arr[np.arange(len(yb)), 1 + ysc] = 1
        arr[np.arange(len(yb)), 1 + len(sc_classes) + yst] = 1

    t1 = time.time()
    ovr_probs = np.empty_like(y_ml_te, dtype=np.float32)
    ovr_probs[:, 0] = pb_mc  # reuse binary ensemble
    ovr_trees = int(m_bin.num_trees())
    for col in range(1, len(label_names)):
        m_c = lgb.train(
            mc_params_bin,
            lgb.Dataset(x_tr, label=y_ml_tr[:, col]),
            num_boost_round=120,
            valid_sets=[lgb.Dataset(x_va, label=y_ml_va[:, col])],
            callbacks=[lgb.early_stopping(15, verbose=False)],
        )
        ovr_probs[:, col] = m_c.predict(x_te, n_jobs=N_JOBS)
        ovr_trees += int(m_c.num_trees())
    ovr_train_s = round(time.time() - t1, 2)

    ovr_preds = (ovr_probs >= 0.5).astype(np.int32)
    ovr_exact = float((ovr_preds == y_ml_te).all(axis=1).mean())
    ovr_micro_f1 = float(f1_score(y_ml_te, ovr_preds, average="micro", zero_division=0))
    ovr_macro_f1 = float(f1_score(y_ml_te, ovr_preds, average="macro", zero_division=0))

    # How often does Multi-Label OvR predict != 1 active Stage (0 stages or >=2 conflicting stages)?
    st_slice = ovr_preds[:, 1 + len(sc_classes) :]
    st_sum = st_slice.sum(axis=1)
    ovr_stage_conflicts = int((st_sum != 1).sum())
    ovr_sc_macro_thr = float(f1_score(y_ml_te[:, 1 : 1 + len(sc_classes)], ovr_preds[:, 1 : 1 + len(sc_classes)], average="macro", zero_division=0))
    ovr_st_macro_thr = float(f1_score(y_ml_te[:, 1 + len(sc_classes) :], st_slice, average="macro", zero_division=0))

    # Full Multi-Task Error Traceback (FP, FN, Scenario Errors, Stage Errors) + Legacy Stage Traceback
    st_errors = []
    fp_errors, fn_errors, sc_errors = [], [], []
    for idx in range(len(test_s)):
        need_fp = pred_bin_cal[idx] == 1 and yb_te[idx] == 0 and len(fp_errors) < 250
        need_fn = pred_bin_cal[idx] == 0 and yb_te[idx] == 1 and len(fn_errors) < 250
        need_sc = pred_sc_mc[idx] != ysc_te_d[idx] and len(sc_errors) < 250
        need_st = pred_st_mc[idx] != yst_te_d[idx] and len(st_errors) < 250
        if not (need_fp or need_fn or need_sc or need_st):
            continue
        s = test_s[idx]
        rec = {
            "test_index": idx,
            "event_uuid": s.get("event_uuid", ""),
            "true_binary": int(yb_te[idx]),
            "pred_binary": int(pred_bin_cal[idx]),
            "pred_prob": round(float(pb_mc[idx]), 6),
            "true_scenario": sc_names[sc_classes[int(ysc_te_d[idx])]],
            "pred_scenario": sc_names[sc_classes[int(pred_sc_mc[idx])]],
            "true_stage": st_names[st_classes[int(yst_te_d[idx])]],
            "pred_stage_multiclass": st_names[st_classes[int(pred_st_mc[idx])]],
            "E_incoming": [id2tok.get(int(t), f"<id:{t}>") for t in s.get("incoming_ids", [])],
            "E_parent": [id2tok.get(int(t), f"<id:{t}>") for t in s.get("parent_ids", [])],
            "E_current": [id2tok.get(int(t), f"<id:{t}>") for t in s.get("current_ids", [])],
        }
        if need_fp:
            fp_errors.append(dict(rec, error_type="FP"))
        if need_fn:
            fn_errors.append(dict(rec, error_type="FN"))
        if need_sc:
            sc_errors.append(dict(rec, error_type="SCENARIO_ERR"))
        if need_st:
            st_errors.append(dict(rec, error_type="STAGE_ERR"))
    (OUT_DIR / f"{name.lower()}_ml_stage_error_traceback.json").write_text(
        json.dumps(st_errors[:200], indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (OUT_DIR / f"{name.lower()}_ml_error_traceback.json").write_text(
        json.dumps({
            "dataset": name,
            "val_calibrated_thr": thr_val,
            "false_positives": fp_errors,
            "false_negatives": fn_errors,
            "scenario_errors": sc_errors,
            "stage_errors": st_errors,
        }, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    if name == "OpTC":
        models_dir = OUT_DIR / "models"
        models_dir.mkdir(parents=True, exist_ok=True)
        m_bin.save_model(str(models_dir / "ml_optc_binary.txt"))
        m_sc.save_model(str(models_dir / "ml_optc_scenario.txt"))
        m_st.save_model(str(models_dir / "ml_optc_stage.txt"))
        (models_dir / "ml_optc_meta.json").write_text(
            json.dumps({
                "vocab_size": int(vocab_size),
                "sc_classes": [int(c) for c in sc_classes],
                "st_classes": [int(c) for c in st_classes],
                "val_calibrated_thr": float(thr_val),
            }, indent=2),
            encoding="utf-8",
        )

        cm_bin = confusion_matrix(yb_te, pred_bin_cal, labels=[0, 1])
        cm_sc = confusion_matrix(ysc_te_d, pred_sc_mc, labels=list(range(len(sc_classes))))
        cm_st = confusion_matrix(yst_te_d, pred_st_mc, labels=list(range(len(st_classes))))
        _plot_cm(cm_bin, ["BENIGN", "MALICIOUS"], "Confusion Matrix\nLightGBM Multi-Task — OpTC Binary", OUT_DIR / "cm_ml_optc_binary.png", is_bin=True, figsize=(5.6, 5.6), fsize=13)
        _plot_cm(cm_sc, [sc_names[c] for c in sc_classes], "Confusion Matrix\nLightGBM Multi-Task — OpTC Scenario", OUT_DIR / "cm_ml_optc_scenario.png", figsize=(6.8, 6.4), fsize=10)
        _plot_cm(cm_st, [st_names[c] for c in st_classes], "Confusion Matrix\nLightGBM Multi-Task — OpTC Stage", OUT_DIR / "cm_ml_optc_stage.png", figsize=(9.5, 8.8), fsize=8)

    res = {
        "dataset": name,
        "counts": {"train": len(train_s), "val": len(val_s), "test": len(test_s), "vocab": vocab_size},
        "seen_vs_unseen_attack_audit": seen_unseen_audit,
        "separate_multiclass_lgbm": {
            "num_separate_models": 3,
            "total_trees": int(m_bin.num_trees() + m_sc.num_trees() * len(sc_classes) + m_st.num_trees() * len(st_classes)),
            "train_seconds": mc_train_s,
            "val_calibrated_thr": thr_val,
            "binary_precision": float(p_b),
            "binary_recall": float(r_b),
            "binary_f1": float(f1_b),
            "binary_precision_val_thr": float(p_c),
            "binary_recall_val_thr": float(r_c),
            "binary_f1_val_thr": float(f1_c),
            "pr_auc": pr_auc_b,
            "roc_auc": roc_auc_b,
            "scenario_macro_f1": float(sc_rep["macro avg"]["f1-score"]),
            "stage_macro_f1": float(st_rep["macro avg"]["f1-score"]),
            "stage_weighted_f1": float(st_rep["weighted avg"]["f1-score"]),
            "per_stage_f1": {st_names[c]: round(float(st_rep[st_names[c]]["f1-score"]), 4) for c in st_classes},
            "cross_head_contradictions": mc_contradictions,
            "joint_all3_exact_acc": mc_exact_joint,
        },
        "multilabel_ovr_lgbm": {
            "num_independent_binary_models": len(label_names),
            "total_trees": ovr_trees,
            "train_seconds": ovr_train_s,
            "multilabel_exact_match": ovr_exact,
            "multilabel_micro_f1": ovr_micro_f1,
            "multilabel_macro_f1": ovr_macro_f1,
            "scenario_macro_f1_at_05": ovr_sc_macro_thr,
            "stage_macro_f1_at_05": ovr_st_macro_thr,
            "stage_cardinality_conflicts": ovr_stage_conflicts,
            "stage_conflict_rate": round(ovr_stage_conflicts / max(1, len(test_s)), 6),
        },
        "elapsed_total_s": round(time.time() - t_start, 2),
    }
    print(json.dumps(res, indent=2), flush=True)
    return res


def main() -> None:
    optc_sc_names = {0: "Benign", 1: "SC1_EmpireStaging", 2: "SC2_CustomEmpireLateral", 3: "SC3_MaliciousUpdate"}
    optc_st_names = {
        0: "Benign", 1: "Execution", 2: "Defense_Evasion_Injection", 3: "Defense_Evasion_AMSI",
        4: "Discovery", 5: "Credential_Access", 6: "Lateral_Movement", 7: "Persistence",
        8: "Command_and_Control", 9: "Collection_Exfiltration",
    }
    theia_sc_names = {0: "Benign", 1: "NationState_Firefox_Drakon", 2: "BrowserExtension_MicroAPT"}
    theia_st_names = {
        0: "Benign", 1: "Initial_Compromise", 2: "Execution_PrivilegeEscalation",
        3: "Discovery_Reconnaissance", 4: "C2_Exfiltration",
    }

    th_tr, th_va, th_te, th_v, th_id2tok = load_theia_splits()
    th_res = run_domain_benchmark("THEIA", th_tr, th_va, th_te, th_v, theia_sc_names, theia_st_names, th_id2tok)

    op_tr, op_va, op_te, op_v, op_id2tok = load_optc_splits(max_benign_train=300_000)
    op_res = run_domain_benchmark("OpTC", op_tr, op_va, op_te, op_v, optc_sc_names, optc_st_names, op_id2tok)

    summary = {"theia": th_res, "optc": op_res}
    (OUT_DIR / "ml_multilabel_vs_dl_benchmark.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("Saved benchmark summary to", OUT_DIR / "ml_multilabel_vs_dl_benchmark.json")

    zip_path = OUT_DIR / "optc_ml_results.zip"
    bundle = [
        OUT_DIR / "ml_multilabel_vs_dl_benchmark.json",
        OUT_DIR / "optc_ml_error_traceback.json",
        OUT_DIR / "optc_ml_stage_error_traceback.json",
        OUT_DIR / "theia_ml_error_traceback.json",
        OUT_DIR / "cm_ml_optc_binary.png",
        OUT_DIR / "cm_ml_optc_scenario.png",
        OUT_DIR / "cm_ml_optc_stage.png",
        OUT_DIR / "models/ml_optc_binary.txt",
        OUT_DIR / "models/ml_optc_scenario.txt",
        OUT_DIR / "models/ml_optc_stage.txt",
        OUT_DIR / "models/ml_optc_meta.json",
    ]
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for fp in bundle:
            if fp.is_file():
                zf.write(fp, arcname=str(fp.relative_to(OUT_DIR)))
    print(f"Created OpTC ML bundle -> {zip_path} ({zip_path.stat().st_size / (1024*1024):.2f} MB)")


if __name__ == "__main__":
    main()
