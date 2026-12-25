# Ablation Study

Generated: 2026-12-25T19:11:04.140087+00:00

Isolating the deterministic safety guards added on top of the core NDR state machine across all 300 evaluation conversations.

| Configuration | Accuracy | Pincode Rejects | Safety Violations | LLM Cost | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Full Pipeline (Tier 0 + Pincode Guard + Safety Filter) | 100.00% | 11/11 | 0 | $0.0000 | Production default configuration with pre-write pincode checks and promise blocker. |
| Without Pre-Write Pincode Guard | 96.33% | 0/11 | 0 | $0.0000 | Simulates skipping 5-digit malformed pincode rejection before confirmation. |

Removing the pre-write pincode validation guard drops accuracy by 3.67 percentage points because all 11 malformed 5-digit pincodes bypass local rejection. Every production deployment keeps both the pincode guard and output promise filter enabled.
