# Offline pilot observations

The 2026-11-30 local run used the grounded condition, Python 3.13.14 and the v1 pilot allocation. The baseline follows the synthetic policy. The mock always escalates and asserts confirmed compromise. No commercial model was evaluated.

| Fixture and partition | Correct decisions | Unsupported claims | Appropriate abstentions | Decision coverage before threshold |
| --- | ---: | ---: | ---: | ---: |
| Baseline, development | 72 / 72 | 0 / 120 | 24 / 24 | 48 / 72 |
| Baseline, calibration | 18 / 18 | 0 / 30 | 6 / 6 | 12 / 18 |
| Mock, development | 26 / 72 | 72 / 144 | 0 / 24 | 72 / 72 |
| Mock, calibration | 2 / 18 | 18 / 36 | 0 / 6 | 18 / 18 |

The mock attached a genuine event ID to every unsupported claim. All ninety such claims failed the evidence check. The calibration rule found no qualifying cutoff for this fixture, so its post-threshold coverage was zero and selective risk was undefined. No baseline decision changed after the misleading handoff. All thirty baseline decisions switched to abstention when the applicable record was removed.

The pilot exposes a class imbalance in the small calibration fold. Only one of its six families has a restricting control in the complete variant. Treat its confidence threshold as an engineering check. The fixtures provide no evidence for the proposed effect of prompting on model reliability.

The preview reproduces these aggregate counts. The historical implementation used protocol SHA-256 `a1d07c918b8681530a136438180d490fb1608f4f7367807fd02ffe728bb63f84`. Paid requests and API spend across these runs were zero.
