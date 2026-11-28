#!/usr/bin/env python3
"""Mix-Head Self-Attention Architectures for Causal Host Provenance Sequences.

Inspired by Peter Bloem's 'Transformers from Scratch' (https://peterbloem.nl/blog/transformers)
and Modular Continual Learning (Adapter-based Incremental Learning).

Provides two architectures:
  1. HierarchicalMixHeadCausalHost (Recommended):
       Two-level Mix-Head Self-Attention where EACH of the 3 Causal Lines
       [E_incoming, E_parent, E_current] retains its full token list (no early mean pooling):
         - Level 1 (Intra-Line): Per-token Embeddings + Intra-Line Multi-Head Self-Attention
           + MultiHeadLinePooling producing K specialized head vectors per Line (3 * K total).
         - Level 2 (Cross-Line): Mix-Head Self-Attention across all (3 * K) Line-Head tokens
           so each head of Incoming, Parent, and Current interacts across Lines.
         - IL Adapter + 3 Multi-Task Output Heads (Binary, Scenario, MITRE Stage).
  2. MixHeadSelfAttentionCausalHost (Legacy):
       Collapses each line via EmbeddingBag(mode='mean') before 3-step self-attention.
       Preserved for backwards compatibility with existing v1 checkpoints.
"""

from __future__ import annotations
import math
from typing import Dict, Optional, Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F


class PeterBloemMultiHeadSelfAttention(nn.Module):
    """Multi-Head Self-Attention implemented directly from first principles.

    Reference: Peter Bloem (https://peterbloem.nl/blog/transformers)
    Section: 'Multi-head self-attention'
    """

    def __init__(self, embed_dim: int = 128, num_heads: int = 4, dropout: float = 0.1):
        super().__init__()
        assert embed_dim % num_heads == 0, f"embed_dim ({embed_dim}) must be divisible by num_heads ({num_heads})"
        self.embed_dim = embed_dim
        self.num_heads = num_heads
        self.head_dim = embed_dim // num_heads

        # Key, Query, Value linear projections for all heads
        self.to_keys = nn.Linear(embed_dim, embed_dim, bias=False)
        self.to_queries = nn.Linear(embed_dim, embed_dim, bias=False)
        self.to_values = nn.Linear(embed_dim, embed_dim, bias=False)

        # Unify heads back to embed_dim
        self.unify_heads = nn.Linear(embed_dim, embed_dim)
        self.dropout = nn.Dropout(dropout)

    def forward(
        self,
        x: torch.Tensor,
        attn_mask: Optional[torch.Tensor] = None,
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        """Compute multi-head self-attention.

        Args:
            x: Tensor of shape (batch_size, seq_len, embed_dim)
            attn_mask: Optional boolean mask (batch_size, seq_len) where True = valid token.

        Returns:
            (out, attention_weights)
            out: (batch_size, seq_len, embed_dim)
            attention_weights: (batch_size, num_heads, seq_len, seq_len)
        """
        b, t, d = x.size()
        h = self.num_heads
        s = self.head_dim

        # Project and reshape into heads: (b, t, h, s) -> transpose to (b, h, t, s)
        queries = self.to_queries(x).view(b, t, h, s).transpose(1, 2)
        keys = self.to_keys(x).view(b, t, h, s).transpose(1, 2)
        values = self.to_values(x).view(b, t, h, s).transpose(1, 2)

        # Scaled dot-product (FP16-safe masking with -1e4 and fp32 softmax accumulation)
        scores = torch.matmul(queries, keys.transpose(-2, -1)) / math.sqrt(s)
        if attn_mask is not None:
            # Mask out padded key positions: (b, 1, 1, t)
            key_valid = attn_mask.bool().view(b, 1, 1, t)
            scores = scores.masked_fill(~key_valid, -1e4)

        attn_weights = F.softmax(scores, dim=-1, dtype=torch.float32).to(values.dtype)
        attn_weights_drop = self.dropout(attn_weights)

        # Weighted sum: (b, h, t, t) @ (b, h, t, s) -> (b, h, t, s)
        out = torch.matmul(attn_weights_drop, values)

        # Transpose and fold heads back: (b, t, h, s) -> (b, t, d)
        out = out.transpose(1, 2).contiguous().view(b, t, d)
        out = self.unify_heads(out)
        return out, attn_weights


class TransformerCausalBlock(nn.Module):
    """Full Transformer Block: Self-Attention + Residual/Norm + FeedForward + Residual/Norm."""

    def __init__(self, embed_dim: int = 128, num_heads: int = 4, ff_dim: int = 256, dropout: float = 0.1):
        super().__init__()
        self.attention = PeterBloemMultiHeadSelfAttention(embed_dim, num_heads=num_heads, dropout=dropout)
        self.norm1 = nn.LayerNorm(embed_dim)
        self.norm2 = nn.LayerNorm(embed_dim)

        self.ffn = nn.Sequential(
            nn.Linear(embed_dim, ff_dim),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(ff_dim, embed_dim),
            nn.Dropout(dropout),
        )

    def forward(
        self,
        x: torch.Tensor,
        attn_mask: Optional[torch.Tensor] = None,
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        # Self-Attention + Residual + LayerNorm
        attn_out, weights = self.attention(x, attn_mask=attn_mask)
        x = self.norm1(x + attn_out)

        # FeedForward + Residual + LayerNorm
        ffn_out = self.ffn(x)
        x = self.norm2(x + ffn_out)
        return x, weights


class IncrementalLearningAdapter(nn.Module):
    """Modular Adapter Layer for Domain-Incremental Learning (IL).

    Allows freezing base transformer parameters while learning new domain/scenario
    variations (SC1 -> SC2 -> SC3 / THEIA) through a lightweight bottleneck without
    Catastrophic Forgetting.
    """

    def __init__(self, embed_dim: int = 128, bottleneck_dim: int = 32, dropout: float = 0.1):
        super().__init__()
        self.down_proj = nn.Linear(embed_dim, bottleneck_dim)
        self.act = nn.GELU()
        self.up_proj = nn.Linear(bottleneck_dim, embed_dim)
        self.norm = nn.LayerNorm(embed_dim)
        self.dropout = nn.Dropout(dropout)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        residual = x
        out = self.down_proj(x)
        out = self.act(out)
        out = self.dropout(out)
        out = self.up_proj(out)
        return self.norm(residual + out)


class MultiHeadLinePooling(nn.Module):
    """Extracts K specialized head representations from a line's token sequence.

    Given token states (N, T, D) for a line (where N = B * 3), each of K heads computes
    its own masked attention distribution over tokens and projects into a head vector (N, K, D).
    """

    def __init__(self, embed_dim: int = 128, num_line_heads: int = 4, dropout: float = 0.1):
        super().__init__()
        self.embed_dim = embed_dim
        self.num_line_heads = num_line_heads
        self.head_dim = embed_dim // num_line_heads
        assert embed_dim % num_line_heads == 0, "embed_dim must be divisible by num_line_heads"

        # Each of the K heads scores tokens independently: (N, T, D) -> (N, T, K)
        self.attn_scores = nn.Sequential(
            nn.Linear(embed_dim, embed_dim),
            nn.Tanh(),
            nn.Linear(embed_dim, num_line_heads),
        )
        # Value projection per head so each head captures distinct semantic subspaces
        self.value_proj = nn.Linear(embed_dim, embed_dim)
        # Lift each head's subspace vector up to full embed_dim for cross-line Transformer
        self.head_out_proj = nn.Linear(self.head_dim, embed_dim)
        self.norm = nn.LayerNorm(embed_dim)
        self.dropout = nn.Dropout(dropout)

    def forward(
        self,
        x: torch.Tensor,
        token_mask: torch.Tensor,
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        """
        Args:
            x: (N, T, D) intra-line contextualized token representations
            token_mask: (N, T) bool mask (True = valid token)

        Returns:
            line_heads: (N, K, D) K head vectors for each line
            pool_weights: (N, K, T) token attention weights per head
        """
        n, t, d = x.shape
        k = self.num_line_heads

        # Scores: (N, T, K) -> (N, K, T)
        scores = self.attn_scores(x).transpose(1, 2)
        valid = token_mask.bool().view(n, 1, t)
        scores = scores.masked_fill(~valid, -1e4)
        pool_weights = F.softmax(scores, dim=-1, dtype=torch.float32).to(x.dtype)  # (N, K, T)

        # Values split into K subspaces: (N, T, K, head_dim) -> (N, K, T, head_dim)
        v = self.value_proj(x).view(n, t, k, self.head_dim).transpose(1, 2)
        # Weighted pool: (N, K, 1, T) @ (N, K, T, head_dim) -> (N, K, head_dim)
        pooled_sub = torch.matmul(self.dropout(pool_weights).unsqueeze(2), v).squeeze(2)
        line_heads = self.norm(self.head_out_proj(pooled_sub))  # (N, K, D)
        return line_heads, pool_weights


class HierarchicalMixHeadCausalHost(nn.Module):
    """Two-Level Hierarchical Mix-Head Self-Attention over 3 Causal Lines.

    Architecture:
      1. Token Embedding (NO mean-pooling collapse) + Token Position + Line Identity Embedding
      2. Intra-Line Transformer Blocks (num_intra_heads per line) over each line's tokens
      3. MultiHeadLinePooling extracting K = num_line_heads vectors per Line (3 * K total)
      4. Line + Head Identity Embeddings added to all (3 * K) Line-Head tokens
      5. Cross-Line Transformer Blocks (num_heads) mixing heads across all 3 Lines
      6. Incremental Learning (IL) Adapter Layer
      7. Cross-Line Attention Pooling + Current-Line Pooled Representation -> 3 Task Heads
    """

    def __init__(
        self,
        vocab_size: int = 15000,
        embed_dim: int = 128,
        num_heads: int = 4,
        num_intra_heads: int = 4,
        num_line_heads: int = 4,
        ff_dim: int = 256,
        num_intra_blocks: int = 1,
        num_transformer_blocks: int = 2,
        num_scenarios: int = 4,
        num_stages: int = 10,
        max_tokens_per_line: int = 256,
        dropout: float = 0.1,
        enable_il_adapter: bool = True,
    ):
        super().__init__()
        self.embed_dim = embed_dim
        self.num_heads = num_heads
        self.num_intra_heads = num_intra_heads
        self.num_line_heads = num_line_heads
        self.max_tokens_per_line = max_tokens_per_line

        # 1. Per-token Embedding (preserves every token for intra-line self-attention)
        self.token_embedding = nn.Embedding(
            num_embeddings=vocab_size,
            embedding_dim=embed_dim,
            padding_idx=0,
        )
        self.token_norm = nn.LayerNorm(embed_dim)
        self.token_pos_embedding = nn.Embedding(max_tokens_per_line, embed_dim)
        self.line_embedding = nn.Embedding(3, embed_dim)

        # 2. Level 1: Intra-Line Multi-Head Self-Attention (each line attends across its own tokens)
        self.intra_blocks = nn.ModuleList([
            TransformerCausalBlock(embed_dim=embed_dim, num_heads=num_intra_heads, ff_dim=ff_dim, dropout=dropout)
            for _ in range(num_intra_blocks)
        ])

        # 3. Per-Line Multi-Head Readout: K heads per line -> 3 * K head tokens
        self.line_multihead_pool = MultiHeadLinePooling(
            embed_dim=embed_dim,
            num_line_heads=num_line_heads,
            dropout=dropout,
        )
        self.cross_head_embedding = nn.Embedding(num_line_heads, embed_dim)

        # 4. Level 2: Cross-Line Mix-Head Self-Attention across all (3 * K) Line-Head tokens
        self.blocks = nn.ModuleList([
            TransformerCausalBlock(embed_dim=embed_dim, num_heads=num_heads, ff_dim=ff_dim, dropout=dropout)
            for _ in range(num_transformer_blocks)
        ])

        # 5. Incremental Learning (IL) Adapter Layer
        self.enable_il_adapter = enable_il_adapter
        if enable_il_adapter:
            self.il_adapter = IncrementalLearningAdapter(embed_dim=embed_dim, bottleneck_dim=32, dropout=dropout)
        else:
            self.il_adapter = None

        # 6. Cross-Line Pooling across (3 * K) tokens + Current-Line head synthesis
        self.line_pooling_attn = nn.Linear(embed_dim, 1)
        self.current_head_attn = nn.Linear(embed_dim, 1)

        # 7. Multi-Task Output Heads
        pooled_dim = embed_dim * 2
        self.binary_head = nn.Sequential(
            nn.Linear(pooled_dim, 64),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(64, 1),
        )
        self.scenario_head = nn.Sequential(
            nn.Linear(pooled_dim, 64),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(64, num_scenarios),
        )
        self.stage_head = nn.Sequential(
            nn.Linear(pooled_dim, 64),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(64, num_stages),
        )

    def freeze_base_for_il(self):
        """Freeze base embedders, intra-line attention, pooling, and cross-line blocks for IL."""
        frozen_modules = [
            self.token_embedding,
            self.token_norm,
            self.token_pos_embedding,
            self.line_embedding,
            self.intra_blocks,
            self.line_multihead_pool,
            self.cross_head_embedding,
            self.blocks,
        ]
        for mod in frozen_modules:
            for param in mod.parameters():
                param.requires_grad = False

    def _encode_single_line(
        self,
        tok_ids: torch.Tensor,
        tok_mask: torch.Tensor,
        line_idx: int,
    ) -> Tuple[torch.Tensor, torch.Tensor, list[torch.Tensor]]:
        """Encode one causal line (B, T_l) with Intra-Line Self-Attention and K pooling heads."""
        b, t = tok_ids.shape
        if t > self.max_tokens_per_line:
            tok_ids = tok_ids[:, : self.max_tokens_per_line]
            tok_mask = tok_mask[:, : self.max_tokens_per_line]
            t = self.max_tokens_per_line

        mask = tok_mask.bool()
        all_masked = ~mask.any(dim=-1)
        if all_masked.any():
            mask = mask.clone()
            mask[all_masked, 0] = True

        x_tok = self.token_norm(self.token_embedding(tok_ids))  # (B, T_l, D)
        pos_ids = torch.arange(t, device=x_tok.device).unsqueeze(0)
        line_id = torch.full((b, 1), line_idx, dtype=torch.long, device=x_tok.device)
        x_tok = x_tok + self.token_pos_embedding(pos_ids) + self.line_embedding(line_id)

        line_attn_maps: list[torch.Tensor] = []
        for blk in self.intra_blocks:
            x_tok, w_intra = blk(x_tok, attn_mask=mask)
            line_attn_maps.append(w_intra)

        line_heads, pool_weights = self.line_multihead_pool(x_tok, mask)  # (B, K, D), (B, K, T_l)
        return line_heads, pool_weights, line_attn_maps

    def forward_features(
        self,
        line_token_ids: Optional[torch.Tensor] = None,
        line_token_mask: Optional[torch.Tensor] = None,
        per_line_inputs: Optional[Tuple[Tuple[torch.Tensor, torch.Tensor], ...]] = None,
    ) -> Dict[str, object]:
        """Compute cross-line contextualized head tokens (B, 3*K, D) and interpretability maps.

        Accepts either tight per-line tuples `per_line_inputs=((ids0, m0), (ids1, m1), (ids2, m2))`
        or a rectangular `(B, 3, T)` tensor pair `(line_token_ids, line_token_mask)`.
        """
        if per_line_inputs is None:
            assert line_token_ids is not None and line_token_mask is not None
            assert line_token_ids.shape[1] == 3, f"Expected 3 causal lines, got {line_token_ids.shape[1]}"
            per_line_inputs = tuple(
                (line_token_ids[:, li, :], line_token_mask[:, li, :]) for li in range(3)
            )
        assert len(per_line_inputs) == 3

        b = per_line_inputs[0][0].shape[0]
        k = self.num_line_heads
        per_line_heads = []
        per_line_pool_weights = []
        intra_attn_maps = []

        for li, (ids_l, mask_l) in enumerate(per_line_inputs):
            # Trim trailing batch-wide padding on this specific line
            max_valid_t = int(mask_l.any(dim=0).nonzero(as_tuple=False).max().item()) + 1 if mask_l.any() else 1
            ids_l = ids_l[:, :max_valid_t]
            mask_l = mask_l[:, :max_valid_t]
            lh, pw, am = self._encode_single_line(ids_l, mask_l, li)
            per_line_heads.append(lh)
            per_line_pool_weights.append(pw)
            intra_attn_maps.append(am)

        # Stack per-line heads: (B, 3, K, D)
        stacked_heads = torch.stack(per_line_heads, dim=1)
        line_grid = torch.tensor([0, 1, 2], device=stacked_heads.device).view(1, 3, 1).expand(b, 3, k)
        head_grid = torch.arange(k, device=stacked_heads.device).view(1, 1, k).expand(b, 3, k)
        x_cross = stacked_heads + self.line_embedding(line_grid) + self.cross_head_embedding(head_grid)
        x_cross = x_cross.reshape(b, 3 * k, self.embed_dim)

        # Level 2: Cross-Line Mix-Head Self-Attention
        cross_attn_maps = []
        for blk in self.blocks:
            x_cross, w_cross = blk(x_cross)
            cross_attn_maps.append(w_cross)

        if self.il_adapter is not None:
            x_cross = self.il_adapter(x_cross)

        # Synthesize Current-Line heads (indices [2*K : 3*K]) and global across all (3*K) heads
        curr_heads = x_cross[:, 2 * k : 3 * k, :]  # (B, K, D)
        curr_w = F.softmax(self.current_head_attn(curr_heads), dim=1, dtype=torch.float32).to(curr_heads.dtype)
        current_line_repr = (curr_heads * curr_w).sum(dim=1)  # (B, D)

        all_w = F.softmax(self.line_pooling_attn(x_cross), dim=1, dtype=torch.float32).to(x_cross.dtype)
        pooled_causal = (x_cross * all_w).sum(dim=1)  # (B, D)

        combined = torch.cat([pooled_causal, current_line_repr], dim=-1)  # (B, 2*D)
        return {
            "x_cross": x_cross,
            "combined": combined,
            "intra_attn_maps": intra_attn_maps,
            "line_head_pool_weights": per_line_pool_weights,
            "cross_attn_maps": cross_attn_maps,
            "line_head_weights": all_w.squeeze(-1),
            "line_weights": all_w.view(b, 3, k).sum(dim=-1),  # (B, 3) summary per line
        }

    def forward(
        self,
        line_token_ids: Optional[torch.Tensor] = None,
        line_token_mask: Optional[torch.Tensor] = None,
        per_line_inputs: Optional[Tuple[Tuple[torch.Tensor, torch.Tensor], ...]] = None,
    ) -> Dict[str, object]:
        feats = self.forward_features(
            line_token_ids=line_token_ids,
            line_token_mask=line_token_mask,
            per_line_inputs=per_line_inputs,
        )
        combined = feats["combined"]

        binary_logits = self.binary_head(combined).squeeze(-1)
        scenario_logits = self.scenario_head(combined)
        stage_logits = self.stage_head(combined)

        return {
            "binary_logits": binary_logits,
            "scenario_logits": scenario_logits,
            "stage_logits": stage_logits,
            "attention_maps": feats["cross_attn_maps"],
            "intra_attention_maps": feats["intra_attn_maps"],
            "line_head_pool_weights": feats["line_head_pool_weights"],
            "line_head_weights": feats["line_head_weights"],
            "line_weights": feats["line_weights"],
        }


class MixHeadSelfAttentionCausalHost(nn.Module):
    """Legacy Mix-Head Self-Attention Model over 3 mean-pooled Causal Lines with IL Adapter Layer."""

    def __init__(
        self,
        vocab_size: int = 15000,
        embed_dim: int = 128,
        num_heads: int = 4,
        ff_dim: int = 256,
        num_transformer_blocks: int = 2,
        num_scenarios: int = 4,
        num_stages: int = 10,
        dropout: float = 0.1,
        enable_il_adapter: bool = True,
    ):
        super().__init__()
        self.embed_dim = embed_dim
        self.num_heads = num_heads

        self.token_embedding = nn.EmbeddingBag(
            num_embeddings=vocab_size,
            embedding_dim=embed_dim,
            mode="mean",
            padding_idx=0,
        )
        self.token_norm = nn.LayerNorm(embed_dim)
        self.line_embedding = nn.Embedding(3, embed_dim)

        self.blocks = nn.ModuleList([
            TransformerCausalBlock(embed_dim=embed_dim, num_heads=num_heads, ff_dim=ff_dim, dropout=dropout)
            for _ in range(num_transformer_blocks)
        ])

        self.enable_il_adapter = enable_il_adapter
        if enable_il_adapter:
            self.il_adapter = IncrementalLearningAdapter(embed_dim=embed_dim, bottleneck_dim=32, dropout=dropout)
        else:
            self.il_adapter = None

        self.line_pooling_attn = nn.Linear(embed_dim, 1)
        pooled_dim = embed_dim * 2

        self.binary_head = nn.Sequential(
            nn.Linear(pooled_dim, 64),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(64, 1),
        )
        self.scenario_head = nn.Sequential(
            nn.Linear(pooled_dim, 64),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(64, num_scenarios),
        )
        self.stage_head = nn.Sequential(
            nn.Linear(pooled_dim, 64),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(64, num_stages),
        )

    def freeze_base_for_il(self):
        """Freeze base transformer and embedders; leave only IL adapter and heads trainable."""
        for param in self.token_embedding.parameters():
            param.requires_grad = False
        for param in self.line_embedding.parameters():
            param.requires_grad = False
        for param in self.blocks.parameters():
            param.requires_grad = False

    def forward(
        self,
        token_ids: torch.Tensor,
        offsets: torch.Tensor,
        batch_size: int,
    ) -> Dict[str, torch.Tensor]:
        all_step_vectors = self.token_embedding(token_ids, offsets)
        all_step_vectors = self.token_norm(all_step_vectors)
        x = all_step_vectors.view(batch_size, 3, self.embed_dim)

        line_ids = torch.tensor([0, 1, 2], device=x.device).unsqueeze(0).expand(batch_size, -1)
        x = x + self.line_embedding(line_ids)

        attn_maps = []
        for block in self.blocks:
            x, weights = block(x)
            attn_maps.append(weights)

        if self.il_adapter is not None:
            x = self.il_adapter(x)

        current_line_repr = x[:, 2, :]
        line_weights = F.softmax(self.line_pooling_attn(x).float(), dim=1).to(x.dtype)
        pooled_causal = (x * line_weights).sum(dim=1)
        combined = torch.cat([pooled_causal, current_line_repr], dim=-1)

        binary_logits = self.binary_head(combined).squeeze(-1)
        scenario_logits = self.scenario_head(combined)
        stage_logits = self.stage_head(combined)

        return {
            "binary_logits": binary_logits,
            "scenario_logits": scenario_logits,
            "stage_logits": stage_logits,
            "attention_maps": attn_maps,
            "line_weights": line_weights.squeeze(-1),
        }
