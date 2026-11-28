# Workspace file-role map

The historical root `code/` layout in AGENTS.md has moved into domain branches.
This map covers the ATLASv2 DL investigation (2026-11-11).

| Path | Role |
| --- | --- |
| `IL/draw_dl_il_overview.py` | Conceptual diagram of the DL incremental architecture; exports `IL/DL_IL_architecture_overview.{png,svg,pdf}` without dimensions or hyperparameters, with enlarged black text and stronger strokes for projection. Preserves the detailed original diagram. |
| `IL/dataset_1-ATLASv2/code/preprocess/` | Shared CBC adapter, heuristic event labels, scenario split, process stage lookup; also used by Host ML. |
| `IL/dataset_1-ATLASv2/code/DL/preprocess/build_network_shards.py` | Local sequence builder; four categorical fields, host-role bit, time deltas; generated shards under `preprocess/output/`. |
| `IL/dataset_1-ATLASv2/code/DL/model/bilstm.py` | Packed BiLSTM, attention pooling, binary and conditional stage heads. |
| `IL/dataset_1-ATLASv2/code/DL/preprocess/provenance_context.py` | Label-blind CBC graph context: actor/relation structure, observed parent, typed incoming edges and recent image writer; strict past and bounded state. |
| `IL/dataset_1-ATLASv2/code/DL/preprocess/build_provenance_context.py` | Fits extra vocabulary on TRAIN events and enriches frozen legacy shards without changing base tensors, labels or membership; publishes under `DL/output/provenance_context_20261111/data/`. |
| `IL/dataset_1-ATLASv2/code/DL/model/train_provenance_context.py` | Paired none/event/graph BiLSTM ablations from identical v5 weights; zero-initialized optional context projection, validation-only selection, per-sample predictions. |
| `IL/dataset_1-ATLASv2/code/DL/preprocess/process_graph_data.py` | Label-blind window-end two-hop graph construction and separately invoked weak-label review; process sequences, typed edges and explicit unknown masks. |
| `IL/dataset_1-ATLASv2/code/DL/preprocess/build_process_graph.py` | Builds new process-graph datasets and a source-line-linked review ledger from existing audited events; original artifacts stay frozen. |
| `IL/dataset_1-ATLASv2/code/DL/model/process_graph.py` | Process GRU, optional two-layer typed message passing, and multi-label multiple-instance stage presence; no separate binary veto head. |
| `IL/dataset_1-ATLASv2/code/DL/model/train_process_graph.py` | Process/graph × original/reviewed supervision experiment from scratch; validation-only calibration/checkpoints; outputs under `DL/output/process_graph_20261111/`. |
| `IL/dataset_1-ATLASv2/code/DL/preprocess/build_process_supervision.py` | Separate weak targets for current-process auxiliary loss; unknown windows/processes are masked, no neighbour/ancestor labels become inputs. |
| `IL/dataset_1-ATLASv2/code/DL/audit/summarize_process_graph.py` | Original and retained-evidence cohort comparisons, legacy-stage compatibility and early-window diagnostics. |
| `IL/dataset_1-ATLASv2/code/DL/audit/explain_process_graph.py` | Highest-scoring central process, raw source lines and fixed-weight edge removal for each baseline FP/FN case. |
| `IL/dataset_1-ATLASv2/code/DL/audit/trace_provenance_errors.py` | Source-line-linked error graphs and audit-only supervision annotations. |
| `IL/dataset_1-ATLASv2/code/DL/audit/occlude_provenance_context.py` | Fixed-weight event deletion and context-group occlusion diagnostics; not a model-selection tool. |
| `IL/dataset_1-ATLASv2/code/DL/audit/summarize_provenance_experiments.py` | Paired six-run tables, prediction changes and scientific comparison figure. |
| `IL/dataset_1-ATLASv2/analyst/dl_provenance_context_20261111.md` | Graph traceback cases, adaptation from ML/paper code, paired DL experiments and leakage boundaries. |
| `IL/dataset_1-ATLASv2/analyst/dl_process_graph_20261111.md` | Ten learned process/graph trials, explicit unknown supervision, process attribution, failed auxiliary correction and validation-selected research candidate; artifact identities under `DL/output/process_graph_20261111/`. |
| `IL/dataset_1-ATLASv2/code/DL/model/dataset.py` | Shard readers, replay buffer, batching. |
| `IL/dataset_1-ATLASv2/code/DL/model/train_local.py` | Local incremental training and validation-only threshold selection. |
| `IL/dataset_1-ATLASv2/code/DL/model/decision_policy.py` | Shared, testable metrics and FPR-constrained threshold policy. |
| `IL/dataset_1-ATLASv2/code/DL/audit/` | Reproducible post-run and raw-data diagnostics; outputs under `DL/output/research_20261111/`. |
| `IL/dataset_1-ATLASv2/code/DL/audit/train_feature_probe.py` | Three-seed target-domain MLP control over encoded event histograms; tests whether recurrence adds value. |
| `IL/dataset_1-ATLASv2/code/DL/preprocess/extract_optc_network_replay.py` | Historical synthetic fixture generator; does not extract real OpTC tensors. No longer a default trainer input. |
| `IL/dataset_1-ATLASv2/code/DL/test/` | Focused regression tests for the research fixes. |
| `IL/dataset_1-ATLASv2/code/DL/notebook/` | Kaggle notebooks; historical embedded code is not automatically synchronized with local changes. |
| `IL/dataset_1-ATLASv2/analyst/dl_root_cause_20261111.md` | Evidence, experiments, literature, limitations and next experiments. |
| `DATASET/ATLASv2_staged/add_stage_column.py` | Historical process-name/host heuristic stage annotator; stages are weak supervision, not independently verified event-stage truth. |
| `DATASET/ATLASv2_staged/RESEARCH_POLICY_20261111.md` | Label status, sensitivity-policy scope and requirements for a verified replacement. |
| `IL/dataset_1-ATLASv2/code/preprocess/build_atlasv2_causal_shards.py` | Full L=3 Causal Triplet generator for ATLASv2 (1.83M events, 184 shards, 13,204 vocab tokens); published in `IL/dataset_1-ATLASv2/output/dl_shards/`. |
| `IL/dataset_1-ATLASv2/code/DL/train_mixhead_atlasv2.py` | Domain-Incremental Learning trainer using frozen OpTC Mix-Head Backbone, 32-dim IL Adapter, 5-stage classifier, and OpTC replay buffer. |
| `IL/dataset_1-ATLASv2/code/kaggle/generate_kaggle_notebook_atlasv2.py` | Generator for Kaggle Dual GPU (T4x2) Continual Learning notebook `ATLASv2-MixHead-IL.ipynb` with self-contained execution, forensic error traceback, and `atlasv2_traceback_results.zip` packaging. |
| `IL/dataset_1-ATLASv2/code/kaggle/pack_kaggle_atlasv2_il.py` | Bundles pre-built ATLASv2 shards, OpTC base checkpoint, modules, and notebook into `IL/dataset_1-ATLASv2/output/kaggle/kaggle_atlasv2_upload.zip`. |
| `IL/dataset_4-THEIA/code/preprocess/theia_schema.py` | Schema definitions, T3 start (`T3_START_NS`), `EDGE_REVERSED_OPS`, index bounds, fail/common-threat/OS-shared-lib exclusions, and OpTC-aligned IP/port/path roles for DARPA TC E3 THEIA. |
| `IL/dataset_4-THEIA/code/preprocess/theia_stage_mapper.py` | Resolves REAPr exclusions (fail chains, contaminated edges, Common Threat 4.6, OS `.so` noise while keeping `/tmp/memtrace.so`) and 3-head labels (Binary, Scenario `0..2`, MITRE Stage `0..4`). |
| `IL/dataset_4-THEIA/code/preprocess/build_theia_causal_shards.py` | Sorts T3 `Parquet/event_table.parquet` chronologically, builds clean L=3 causal shards (`580,048` events across 59 shards) using disjoint 5s/60s windows and OpTC-aligned train-only vocab (`20,937` tokens). |
| `IL/dataset_4-THEIA/code/preprocess/build_optc_replay_bundle.py` | Builds stratified Domain-0 OpTC Experience Replay (`optc_replay_train.pt`, `100,000` samples, `18.23 MB`) and Val eval (`optc_val_eval.pt`, `50,000` samples, `7.22 MB`) bundles covering all 8 non-zero OpTC attack stages for Multi-Domain IL + BWT. |
| `IL/dataset_4-THEIA/code/test/test_theia_labeling.py` | Regression tests covering REAPr fail/contaminated exclusions, `.so`/loader filtering, Stage 1-4 mapping, and OpTC token compatibility. |
| `IL/dataset_4-THEIA/code/test/test_theia_il_model.py` | Regression tests covering `ExpandableMixHeadCausalIL` Epoch-0 equivalence, `Phase A/B/C` parameter groups, mixed `pad_triplets`, 8-stage replay manifest, and Kaggle bundle ZIP CRC. |
| `IL/dataset_4-THEIA/code/kaggle/generate_kaggle_notebook_theia.py` | Generator for Dual-Domain Kaggle Continual Learning notebook `THEIA-MixHead-IL.ipynb`: `ExpandableMixHeadCausalIL` (`domain_blocks` + 3-line residual heads + zero gates), Unified `6`-scenario / `14`-stage heads, Progressive Unfreezing (`A->B->C`), OpTC Replay + LwF distillation, and full 1.25M OpTC Test Backward Transfer (`theia_traceback_results.zip`). |
| `IL/dataset_4-THEIA/code/kaggle/pack_kaggle_theia_il.py` | Bundles clean THEIA shards, OpTC Replay/Val (`optc_il_eval/`), all 125 `optc_test_shards/` (`1,249,689` samples), OpTC base checkpoint, and notebook into `theia_dl_shards.zip` (`25.82 MB`) and `kaggle_theia_upload.zip` (`58.42 MB`). |
| `IL/dataset_4-THEIA/docs/THEIA_GROUND_TRUTH_ANALYSIS.md` | Literature audit summary (`NDSS 2027 Theseus`, `REAPr`, `MAGIC`, `StageFinder`, `RAPiDLe`, `TFLAG`), `.so`/loader & fail exclusion rationale, sample breakdown, and OpTC cross-domain alignment. |
| `Docker/docker-compose.yml` | Multi-container APT inference stack (`optc-ml-service` `:8001`, `optc-dl-service` `:8002`, `optc-soc-ui` `:8080`, plus `--profile kltn` `kltn-bridge` daemon `kltn-optc-theia-scorer`) using `network_mode: host`. |
| `Docker/shared/causal_runtime.py` | Label-blind streaming runtime wrapping `ecar_tokenizer`, `HostProcessContextTracker`, and lazy-loaded `dl_ecar_tokenizer` plus past-only `_LinuxTheiaCausalTracker` for KLTN Linux `auditd` -> THEIA $L=3$ causal triplets. |
| `Docker/shared/schema_adapters.py` | Deterministic zero-leakage schema adapters converting Kellect4APT Windows ETW, Windows Sysmon / Winlogbeat v6 & ECS v7 / PowerShell `800`/`4103`/`4104` / raw EVTX `<Event>` XML, DARPA TC E3 CDM resolved edges, and KLTN normalized `linux-audit` JSON into OpTC/THEIA inference contracts. |
| `Docker/ml-service/app.py` | FastAPI inference service serving Host ML LightGBM (`model-slot-1.txt`, `300` trees, `10,317` features, threshold `0.87427`). |
| `Docker/dl-service/app.py` | FastAPI inference service serving Unified `ExpandableMixHeadCausalIL` (`theia_mixhead_il_best.pt`, `20,937` tokens, Binary + 6 Scenarios + 14 MITRE Stages + Line Attention). |
| `Docker/ui-service/` | SOC Gateway & Web UI (`app.py`, `static/index.html`) stripping truth fields, supporting JSONL/JSON/XML `<Event>`/gzip upload and 1-click TEST demos. |
| `Docker/scripts/` | `export_demo_samples.py` (unseen TEST extractor), `eval_unseen_datasets.py` (`Kellect4APT` + `FiveDirections` zero-shot checks), `eval_github_repos.py` (`OTRF` APT3 + `Splunk attack_data` zero-shot checks), `kltn_model_bridge.py` (Central `host_dl`-only scorer bridge by default via `KLTN_DL_ONLY=1`/`--dl-only` posting per-chunk DL results to `/v1/scores` & `/v1/summaries`). |
| `Docker/tests/test_docker_stack.py` | End-to-end live integration tests verifying container health, all 4 TEST scenarios, blind pastes, `Kellect4APT` / Sysmon XML, and KLTN `linux-audit` / `kltn_windows_xml` adapters. |
| `Openstack/KLTN/serving/kltn_features/optc_ecar.py` | Self-contained endpoint featurizer + vendored `_vendor/{optc_schema_adapters.py,optc_process_context_tracker.py}` enabling `OpTC Seed-02` LightGBM inside `kltn-windows-1` `kltn-agent`. |
| `Openstack/KLTN/scripts/build_optc_seed02_bundle.py` | Packages validated `optc-seed02-host-ml-v1` immutable `bundle.v2` for Windows endpoint ML (`kltn-agent`). |
| `Openstack/KLTN/docs/LOG_AND_DETECTION_POLICY.md` | Active architecture, endpoint ML vs central DL split, edge filtering/forwarding policy, and Neutron `kltn-quarantine` isolation specification. |
| `Openstack/KLTN/ansible/deploy-endpoint-offline.yml` | Airgapped deployment playbook pushing updated `agent.py`, `kltn_features`, per-OS ML bundles (`host-ml-il3-20261114` Linux, `optc-seed02-host-ml-v1` Windows), and filtered Fluent Bit policy without `apt`/`pip` Internet checks. |
| `DL/code/preprocess/model_mixhead_attention.py` | Defines `HierarchicalMixHeadCausalHost` (`Intra-Line` Multi-Head Self-Attention + `MultiHeadLinePooling` extracting $K=4$ heads per Line $\rightarrow 3K=12$ Cross-Line Mix-Head tokens + `IL` adapter + 3 task heads) alongside legacy `MixHeadSelfAttentionCausalHost`. |
| `DL/code/preprocess/causal_dataset.py` | `CausalTripletDataset`, `TokenVocabulary`, `collate_causal_batch` (legacy flat), and `collate_hierarchical_batch` (tight per-line padded token tensors preserving every token in each of the 3 Causal Lines). |
| `DL/code/preprocess/trainer.py` | `MultiTaskLoss` and `MultiTaskTrainer` supporting both hierarchical `per_line_inputs` and legacy `EmbeddingBag` batches with optional FP16 AMP (`use_amp`). |
| `DL/code/preprocess/train_mixhead_attention.py` | DDP CLI trainer defaulting to `--arch hierarchical` with `--num-intra-heads`, `--num-line-heads`, `--amp`, `CosineAnnealingLR`, and `--max-train-shards`/`--max-val-shards` local smoke controls. |
| `DL/code/kaggle/generate_kaggle_notebook_mixhead.py` | Generates `DL/code/kaggle/Mix-Head.ipynb` for Dual T4 full-corpus training (`mixhead_hierarchical_t4x2_full.pt`), 1.25M Test evaluation, Confusion Matrices, Hierarchical Attention maps, and `mixhead_hierarchical_error_traceback.json`; bundled by `pack_kaggle_causal_bilstm.py` into `DL/code/kaggle/kaggle_upload.zip`. |
| `ML/code/benchmark_ml_multilabel_vs_dl.py` | Evaluates LightGBM Multi-Class (`3` separate models) and Multi-Label One-vs-Rest (`14`/`9` binary ensembles) on OpTC (`1.25M` Test) and THEIA (`114.6k` Test), exporting metrics and stage error tracebacks under `ML/code/output/multilabel_benchmark/`. |

Existing run directories and source datasets are preserved. Research experiments use
new output directories and never overwrite earlier checkpoints.
