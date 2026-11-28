#!/usr/bin/env python3
"""Local Domain-Incremental Host ML (LightGBM Base-Margin Residual + Experience Replay) on DARPA TC E3 THEIA."""

from __future__ import annotations

import io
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
from sklearn.metrics import average_precision_score, f1_score, precision_recall_fscore_support, roc_auc_score
import torch

ROOT = Path("/mnt/SSD_Data/optc")
THEIA_DIR = ROOT / "IL/dataset_4-THEIA"
SHARDS_DIR = THEIA_DIR / "output/dl_shards"
OPTC_EVAL_DIR = THEIA_DIR / "output/optc_il_eval"
KAGGLE_ZIP = THEIA_DIR / "output/kaggle/kaggle_theia_upload.zip"
BASE_MODEL_PATH = ROOT / "ML/code/output/host_ml_parent_incoming_seed02/kaggle_output/lgbm_kaggle_results/results/model/model-slot-1.txt"
BASE_VOCAB_PATH = ROOT / "ML/code/output/host_ml_parent_incoming_seed02/vocab.json"
EXT_VOCAB_PATH = SHARDS_DIR / "extended_dl_vocab.json"

OUT_DIR = THEIA_DIR / "output/ml_il_results"
OUT_DIR.mkdir(parents=True, exist_ok=True)

ALPHA = 0.8
N_JOBS = 12


def sigmoid(x: np.ndarray) -> np.ndarray:
    x_clip = np.clip(x, -40.0, 40.0)
    return 1.0 / (1.0 + np.exp(-x_clip))


def build_vocab_map() -> tuple[np.ndarray, int, int]:
    with EXT_VOCAB_PATH.open("r", encoding="utf-8") as f:
        ext_vocab: dict[str, int] = json.load(f)
    with BASE_VOCAB_PATH.open("r", encoding="utf-8") as f:
        ml_vocab: dict[str, int] = json.load(f)

    n_ext = len(ext_vocab)
    n_base = len(ml_vocab)
    dl_to_ml = np.full(n_ext, -1, dtype=np.int32)
    for tok, dl_id in ext_vocab.items():
        if dl_id < 3:
            continue
        ml_id = ml_vocab.get(tok)
        if ml_id is not None:
            dl_to_ml[dl_id] = ml_id
    return dl_to_ml, n_base, n_ext


def samples_to_csr(samples: list[dict], dl_to_ml: np.ndarray, n_base: int, n_ext: int) -> tuple[sparse.csr_matrix, sparse.csr_matrix, np.ndarray]:
    n = len(samples)
    y = np.empty(n, dtype=np.int32)

    base_indptr = np.empty(n + 1, dtype=np.int32)
    ext_indptr = np.empty(n + 1, dtype=np.int32)
    base_indptr[0] = 0
    ext_indptr[0] = 0

    base_cols: list[int] = []
    ext_cols: list[int] = []

    for i, item in enumerate(samples):
        y[i] = int(item["is_malicious"])
        seen_ext = set()
        for k in ("incoming_ids", "parent_ids", "current_ids"):
            for tid in item[k]:
                if tid >= 3:
                    seen_ext.add(tid)
        if seen_ext:
            e_sorted = sorted(seen_ext)
            ext_cols.extend(e_sorted)
            b_list = []
            for tid in e_sorted:
                mid = int(dl_to_ml[tid])
                if mid >= 0:
                    b_list.append(mid)
            if b_list:
                b_list.sort()
                base_cols.extend(b_list)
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
    return x_base, x_ext, y


def load_shard_dir(d: Path) -> list[dict]:
    out: list[dict] = []
    for p in sorted(d.glob("shard_*.pt")):
        out.extend(torch.load(p, map_location="cpu", weights_only=False))
    return out


def eval_binary(y_true: np.ndarray, probs: np.ndarray, thr: float) -> dict:
    preds = (probs >= thr).astype(np.int32)
    tp = int(((preds == 1) & (y_true == 1)).sum())
    fp = int(((preds == 1) & (y_true == 0)).sum())
    tn = int(((preds == 0) & (y_true == 0)).sum())
    fn = int(((preds == 0) & (y_true == 1)).sum())
    prec, rec, f1, _ = precision_recall_fscore_support(y_true, preds, average="binary", zero_division=0)
    fpr = fp / max(1, fp + tn)
    return {
        "threshold": float(thr),
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "precision": float(prec),
        "recall": float(rec),
        "f1": float(f1),
        "fpr": float(fpr),
        "pr_auc": float(average_precision_score(y_true, probs)),
        "roc_auc": float(roc_auc_score(y_true, probs)),
    }


def main() -> None:
    t0 = time.time()
    print("[1/5] Loading vocabularies and base OpTC LightGBM model...", flush=True)
    dl_to_ml, n_base, n_ext = build_vocab_map()
    base_model = lgb.Booster(model_file=str(BASE_MODEL_PATH))

    print("[2/5] Loading THEIA train/val/test & OpTC replay/val...", flush=True)
    theia_train = load_shard_dir(SHARDS_DIR / "train")
    theia_val = load_shard_dir(SHARDS_DIR / "val")
    theia_test = load_shard_dir(SHARDS_DIR / "test")
    optc_replay = torch.load(OPTC_EVAL_DIR / "optc_replay_train.pt", map_location="cpu", weights_only=False)
    optc_val = torch.load(OPTC_EVAL_DIR / "optc_val_eval.pt", map_location="cpu", weights_only=False)

    print(f"  THEIA train={len(theia_train):,} val={len(theia_val):,} test={len(theia_test):,} | OpTC replay={len(optc_replay):,} val={len(optc_val):,}", flush=True)

    train_all = theia_train + optc_replay
    val_all = theia_val + optc_val

    xb_tr, xe_tr, y_tr = samples_to_csr(train_all, dl_to_ml, n_base, n_ext)
    xb_va, xe_va, y_va = samples_to_csr(val_all, dl_to_ml, n_base, n_ext)
    xb_tv, xe_tv, y_tv = samples_to_csr(theia_val, dl_to_ml, n_base, n_ext)
    xb_te, xe_te, y_te = samples_to_csr(theia_test, dl_to_ml, n_base, n_ext)

    print("[3/5] Computing base-margin init_scores & training Residual LightGBM...", flush=True)
    raw_tr = base_model.predict(xb_tr, raw_score=True, n_jobs=N_JOBS)
    raw_va = base_model.predict(xb_va, raw_score=True, n_jobs=N_JOBS)
    raw_tv = base_model.predict(xb_tv, raw_score=True, n_jobs=N_JOBS)
    raw_te = base_model.predict(xb_te, raw_score=True, n_jobs=N_JOBS)

    dtrain = lgb.Dataset(xe_tr, label=y_tr, init_score=ALPHA * raw_tr, free_raw_data=True)
    dval = lgb.Dataset(xe_va, label=y_va, init_score=ALPHA * raw_va, reference=dtrain, free_raw_data=True)

    params = {
        "objective": "binary",
        "metric": "binary_logloss",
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
    delta_model = lgb.train(
        params,
        dtrain,
        num_boost_round=300,
        valid_sets=[dval],
        callbacks=[lgb.early_stopping(30, verbose=False)],
    )
    delta_model.save_model(str(OUT_DIR / "ml_theia_delta_model.txt"))
    print(f"  Best iteration: {delta_model.best_iteration}", flush=True)

    # Calibrate threshold on THEIA Val
    prob_tv = sigmoid(ALPHA * raw_tv + delta_model.predict(xe_tv, raw_score=True, n_jobs=N_JOBS))
    best_thr, best_f1 = 0.5, -1.0
    for thr in np.linspace(0.05, 0.95, 91):
        f1 = f1_score(y_tv, (prob_tv >= thr).astype(np.int32), zero_division=0)
        if f1 > best_f1:
            best_f1 = f1
            best_thr = float(thr)

    prob_te = sigmoid(ALPHA * raw_te + delta_model.predict(xe_te, raw_score=True, n_jobs=N_JOBS))
    theia_test_res = eval_binary(y_te, prob_te, best_thr)
    theia_test_050 = eval_binary(y_te, prob_te, 0.50)

    # Audit Seen vs. Unseen feature triplets on THEIA Test attacks
    train_atk_triplets = {
        (tuple(s["incoming_ids"]), tuple(s["parent_ids"]), tuple(s["current_ids"]))
        for s in theia_train if int(s["is_malicious"]) == 1
    }
    seen_pos_idx = [
        i for i, s in enumerate(theia_test)
        if int(s["is_malicious"]) == 1 and (tuple(s["incoming_ids"]), tuple(s["parent_ids"]), tuple(s["current_ids"])) in train_atk_triplets
    ]
    unseen_pos_idx = [
        i for i, s in enumerate(theia_test)
        if int(s["is_malicious"]) == 1 and (tuple(s["incoming_ids"]), tuple(s["parent_ids"]), tuple(s["current_ids"])) not in train_atk_triplets
    ]
    preds_te_cal = (prob_te >= best_thr).astype(np.int32)
    seen_rec = float(preds_te_cal[seen_pos_idx].mean()) if seen_pos_idx else 0.0
    unseen_rec = float(preds_te_cal[unseen_pos_idx].mean()) if unseen_pos_idx else 0.0
    seen_unseen_audit = {
        "train_unique_attack_triplets": len(train_atk_triplets),
        "test_attack_seen_in_train": len(seen_pos_idx),
        "test_attack_unseen_in_train": len(unseen_pos_idx),
        "seen_attack_recall_at_val_thr": round(seen_rec, 6),
        "unseen_attack_recall_at_val_thr": round(unseen_rec, 6),
    }

    print("[4/5] Evaluating Backward Transfer on full 1,249,689 OpTC Test samples...", flush=True)
    y_optc_all = []
    p_optc_before_all = []
    p_optc_after_all = []
    with zipfile.ZipFile(KAGGLE_ZIP, "r") as zf:
        shard_names = sorted(n for n in zf.namelist() if n.startswith("optc_test_shards/") and n.endswith(".pt"))
        for idx, sname in enumerate(shard_names):
            with zf.open(sname) as f:
                buf = io.BytesIO(f.read())
            samples = torch.load(buf, map_location="cpu", weights_only=False)
            xb_o, xe_o, y_o = samples_to_csr(samples, dl_to_ml, n_base, n_ext)
            raw_o = base_model.predict(xb_o, raw_score=True, n_jobs=N_JOBS)
            delta_o = delta_model.predict(xe_o, raw_score=True, n_jobs=N_JOBS)
            y_optc_all.append(y_o)
            p_optc_before_all.append(sigmoid(raw_o))
            p_optc_after_all.append(sigmoid(ALPHA * raw_o + delta_o))

    y_optc = np.concatenate(y_optc_all)
    p_optc_before = np.concatenate(p_optc_before_all)
    p_optc_after = np.concatenate(p_optc_after_all)

    optc_before_res = eval_binary(y_optc, p_optc_before, 0.87427)
    optc_after_cal = eval_binary(y_optc, p_optc_after, best_thr)
    optc_after_050 = eval_binary(y_optc, p_optc_after, 0.50)

    print("[5/5] Saving metrics, Confusion Matrix PNG, error traceback, and ZIP...", flush=True)
    with EXT_VOCAB_PATH.open("r", encoding="utf-8") as f:
        id2tok = {int(v): str(k) for k, v in json.load(f).items()}

    def build_ml_traceback(samples_list, y_arr, probs_arr, thr: float, max_per_err: int = 300):
        preds = (probs_arr >= thr).astype(np.int32)
        fps, fns = [], []
        for idx, (yt, yp, pr) in enumerate(zip(y_arr, preds, probs_arr)):
            if yp == 1 and yt == 0 and len(fps) < max_per_err:
                s = samples_list[idx]
                fps.append({
                    "index": idx, "error_type": "FP", "event_uuid": s.get("event_uuid", ""),
                    "pred_prob": round(float(pr), 6), "threshold": float(thr),
                    "E_incoming": [id2tok.get(int(t), f"<id:{t}>") for t in s.get("incoming_ids", [])],
                    "E_parent": [id2tok.get(int(t), f"<id:{t}>") for t in s.get("parent_ids", [])],
                    "E_current": [id2tok.get(int(t), f"<id:{t}>") for t in s.get("current_ids", [])],
                })
            elif yp == 0 and yt == 1 and len(fns) < max_per_err:
                s = samples_list[idx]
                fns.append({
                    "index": idx, "error_type": "FN", "event_uuid": s.get("event_uuid", ""),
                    "pred_prob": round(float(pr), 6), "threshold": float(thr),
                    "E_incoming": [id2tok.get(int(t), f"<id:{t}>") for t in s.get("incoming_ids", [])],
                    "E_parent": [id2tok.get(int(t), f"<id:{t}>") for t in s.get("parent_ids", [])],
                    "E_current": [id2tok.get(int(t), f"<id:{t}>") for t in s.get("current_ids", [])],
                })
            if len(fps) >= max_per_err and len(fns) >= max_per_err:
                break
        return {"threshold": float(thr), "fp_sampled": len(fps), "fn_sampled": len(fns), "false_positives": fps, "false_negatives": fns}

    theia_trace_path = OUT_DIR / "ml_theia_error_traceback.json"
    theia_trace_path.write_text(json.dumps(build_ml_traceback(theia_test, y_te, prob_te, best_thr), indent=2, ensure_ascii=False))

    cm = np.array([[theia_test_res["tn"], theia_test_res["fp"]], [theia_test_res["fn"], theia_test_res["tp"]]])
    fig, ax = plt.subplots(figsize=(5.4, 4.5), dpi=160)
    ax.imshow(cm, cmap="Blues")
    ax.set_xticks([0, 1])
    ax.set_yticks([0, 1])
    ax.set_xticklabels(["Benign (0)", "Attack (1)"])
    ax.set_yticklabels(["Benign (0)", "Attack (1)"])
    ax.set_xlabel("Predicted")
    ax.set_ylabel("True")
    ax.set_title(
        f"THEIA Binary Confusion Matrix (ML LightGBM Continual IL)\n"
        f"Thr={best_thr:.2f} | F1={theia_test_res['f1']:.4f} | FPR={theia_test_res['fpr']*100:.4f}%",
        fontsize=10,
    )
    thresh = cm.max() / 2.0
    for i in range(2):
        for j in range(2):
            val = cm[i, j]
            ax.text(j, i, f"{val:,}", ha="center", va="center",
                    color="white" if val > thresh else "black", fontsize=12, fontweight="bold")
    plt.tight_layout()
    cm_path = OUT_DIR / "ml_theia_binary_confusion_matrix.png"
    plt.savefig(cm_path, dpi=160)

    out = {
        "model": "LightGBM Continual Boosting (Base Margin Residual alpha=0.8 + OpTC Experience Replay)",
        "best_iteration": int(delta_model.best_iteration),
        "elapsed_s": round(time.time() - t0, 2),
        "theia_test_calibrated": theia_test_res,
        "theia_test_at_050": theia_test_050,
        "theia_seen_vs_unseen_audit": seen_unseen_audit,
        "optc_test_before_il_at_087427": optc_before_res,
        "optc_test_after_il_calibrated": optc_after_cal,
        "optc_test_after_il_at_050": optc_after_050,
    }
    (OUT_DIR / "ml_theia_il_metrics.json").write_text(json.dumps(out, indent=2))
    zip_path = OUT_DIR / "ml_theia_il_results.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for fp in [
            OUT_DIR / "ml_theia_delta_model.txt",
            OUT_DIR / "ml_theia_il_metrics.json",
            OUT_DIR / "ml_theia_binary_confusion_matrix.png",
            OUT_DIR / "ml_theia_error_traceback.json",
            OUT_DIR / "cm_ml_optc_after_il_050.png",
        ]:
            if fp.is_file():
                zf.write(fp, arcname=fp.name)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
