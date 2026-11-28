#!/usr/bin/env python3
"""Unit and Integration Tests for Flat and Hierarchical Mix-Head Self-Attention Models."""

import sys
import unittest
from pathlib import Path

import torch

PROJECT_ROOT = Path("/mnt/SSD_Data/optc")
DL_CODE_ROOT = PROJECT_ROOT / "DL/code"
DL_PREPROCESS_ROOT = DL_CODE_ROOT / "preprocess"

for p in (str(PROJECT_ROOT), str(DL_CODE_ROOT), str(DL_PREPROCESS_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from preprocess.causal_dataset import collate_hierarchical_batch
from preprocess.model_mixhead_attention import (
    HierarchicalMixHeadCausalHost,
    MixHeadSelfAttentionCausalHost,
    MultiHeadLinePooling,
    PeterBloemMultiHeadSelfAttention,
)


class TestMixHeadSelfAttention(unittest.TestCase):
    def setUp(self):
        self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        self.batch_size = 8
        self.seq_len = 3
        self.embed_dim = 128
        self.num_heads = 4

    def test_peter_bloem_multihead_attention(self):
        mha = PeterBloemMultiHeadSelfAttention(
            embed_dim=self.embed_dim, num_heads=self.num_heads
        ).to(self.device)
        x = torch.randn(self.batch_size, self.seq_len, self.embed_dim, device=self.device)
        mask = torch.tensor([[True, True, False]] * self.batch_size, device=self.device)
        out, weights = mha(x, attn_mask=mask)

        self.assertEqual(out.shape, (self.batch_size, self.seq_len, self.embed_dim))
        self.assertEqual(
            weights.shape, (self.batch_size, self.num_heads, self.seq_len, self.seq_len)
        )
        # Padded key position (index 2) must receive zero attention weight
        self.assertTrue(torch.allclose(weights[:, :, :, 2], torch.zeros_like(weights[:, :, :, 2]), atol=1e-6))
        sums = weights.sum(dim=-1)
        self.assertTrue(torch.allclose(sums, torch.ones_like(sums), atol=1e-5))

    def test_multihead_line_pooling_masking(self):
        pool = MultiHeadLinePooling(embed_dim=self.embed_dim, num_line_heads=4).to(self.device)
        x = torch.randn(6, 10, self.embed_dim, device=self.device)
        mask = torch.zeros(6, 10, dtype=torch.bool, device=self.device)
        mask[:, :4] = True
        heads, weights = pool(x, mask)

        self.assertEqual(heads.shape, (6, 4, self.embed_dim))
        self.assertEqual(weights.shape, (6, 4, 10))
        self.assertTrue(torch.allclose(weights[:, :, 4:], torch.zeros_like(weights[:, :, 4:]), atol=1e-6))
        self.assertTrue(torch.allclose(weights.sum(dim=-1), torch.ones(6, 4, device=self.device), atol=1e-5))

    def test_hierarchical_model_forward_backward_and_il(self):
        samples = [
            {
                "incoming_ids": [5, 8, 12],
                "parent_ids": [3, 9, 15, 22, 31],
                "current_ids": [10, 20, 30, 40, 50, 60, 70],
                "is_malicious": i % 2,
                "scenario_id": i % 4,
                "stage_id": i % 10,
            }
            for i in range(self.batch_size)
        ]
        batch = collate_hierarchical_batch(samples)
        per_line = batch["per_line_inputs"]
        self.assertEqual(len(per_line), 3)
        self.assertEqual(per_line[0][0].shape, (self.batch_size, 3))
        self.assertEqual(per_line[1][0].shape, (self.batch_size, 5))
        self.assertEqual(per_line[2][0].shape, (self.batch_size, 7))

        model = HierarchicalMixHeadCausalHost(
            vocab_size=1000,
            embed_dim=self.embed_dim,
            num_heads=4,
            num_intra_heads=4,
            num_line_heads=4,
            num_intra_blocks=1,
            num_transformer_blocks=2,
            num_scenarios=4,
            num_stages=10,
            enable_il_adapter=True,
        ).to(self.device)

        per_line_dev = tuple((ids.to(self.device), m.to(self.device)) for ids, m in per_line)
        outputs = model(per_line_inputs=per_line_dev)

        self.assertEqual(outputs["binary_logits"].shape, (self.batch_size,))
        self.assertEqual(outputs["scenario_logits"].shape, (self.batch_size, 4))
        self.assertEqual(outputs["stage_logits"].shape, (self.batch_size, 10))
        # 3 lines * 4 heads/line = 12 cross-line tokens
        self.assertEqual(len(outputs["attention_maps"]), 2)
        self.assertEqual(outputs["attention_maps"][0].shape, (self.batch_size, 4, 12, 12))
        self.assertEqual(len(outputs["intra_attention_maps"]), 3)
        self.assertEqual(outputs["intra_attention_maps"][0][0].shape, (self.batch_size, 4, 3, 3))
        self.assertEqual(outputs["intra_attention_maps"][2][0].shape, (self.batch_size, 4, 7, 7))
        self.assertEqual(outputs["line_head_pool_weights"][2].shape, (self.batch_size, 4, 7))
        self.assertEqual(outputs["line_head_weights"].shape, (self.batch_size, 12))
        self.assertEqual(outputs["line_weights"].shape, (self.batch_size, 3))

        loss = (
            outputs["binary_logits"].sum()
            + outputs["scenario_logits"].sum()
            + outputs["stage_logits"].sum()
        )
        loss.backward()
        self.assertIsNotNone(model.token_embedding.weight.grad)
        self.assertIsNotNone(model.line_multihead_pool.attn_scores[0].weight.grad)

        # Verify IL freezing leaves base frozen and IL adapter + task heads trainable
        model.freeze_base_for_il()
        self.assertFalse(model.token_embedding.weight.requires_grad)
        for p in model.intra_blocks.parameters():
            self.assertFalse(p.requires_grad)
        for p in model.blocks.parameters():
            self.assertFalse(p.requires_grad)
        self.assertTrue(model.il_adapter.down_proj.weight.requires_grad)
        self.assertTrue(model.binary_head[0].weight.requires_grad)

    def test_legacy_flat_model_forward_and_backward(self):
        model = MixHeadSelfAttentionCausalHost(
            vocab_size=1000,
            embed_dim=self.embed_dim,
            num_heads=self.num_heads,
            num_transformer_blocks=2,
            num_scenarios=4,
            num_stages=10,
        ).to(self.device)

        num_steps = self.batch_size * 3
        tokens_per_step = 5
        token_ids = torch.randint(1, 1000, (num_steps * tokens_per_step,), device=self.device)
        offsets = torch.arange(0, num_steps * tokens_per_step, tokens_per_step, device=self.device)

        outputs = model(token_ids, offsets, self.batch_size)
        self.assertEqual(outputs["binary_logits"].shape, (self.batch_size,))
        self.assertEqual(outputs["scenario_logits"].shape, (self.batch_size, 4))
        self.assertEqual(outputs["stage_logits"].shape, (self.batch_size, 10))
        self.assertEqual(len(outputs["attention_maps"]), 2)
        self.assertEqual(outputs["line_weights"].shape, (self.batch_size, 3))

        loss = (
            outputs["binary_logits"].sum()
            + outputs["scenario_logits"].sum()
            + outputs["stage_logits"].sum()
        )
        loss.backward()
        self.assertIsNotNone(model.token_embedding.weight.grad)
        self.assertIsNotNone(model.binary_head[0].weight.grad)

        model.freeze_base_for_il()
        self.assertFalse(model.token_embedding.weight.requires_grad)
        for p in model.blocks.parameters():
            self.assertFalse(p.requires_grad)
        self.assertTrue(model.il_adapter.down_proj.weight.requires_grad)
        self.assertTrue(model.binary_head[0].weight.requires_grad)


if __name__ == "__main__":
    unittest.main()
