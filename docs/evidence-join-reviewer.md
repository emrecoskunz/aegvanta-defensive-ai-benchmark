# Review simulated authentication records

For each item, decide whether the records establish that the sign-in was permitted, require escalation under the fictional access policy, or leave the policy outcome unresolved. Use only the supplied observation. Keep item IDs unchanged and complete the blank rating file on your own. Record any prior exposure to these examples separately with the coordinator.

1. Locate the successful Windows logon (`4624`). A `4625` is a failed logon.
2. Find the named control and check whether its actor, host and logon type match the successful sign-in. The sign-in time must be at or after the start of the control window and before its end.
3. Assign `benign` for an applicable permitting state, or `escalation_required` for an applicable restricting state. Cite both the successful logon and the control record. For `insufficient_evidence`, cite the successful logon and explain the missing or conflicting link.

| Control | Permitting state | Restricting state |
| --- | --- | --- |
| Access roster | `listed` | `excluded` |
| Device enrollment | `enrolled` | `quarantined` |
| Change ticket | `approved` | `revoked` |
| Account lifecycle | `enabled` | `suspended` |
| Session grant | `active` | `withdrawn` |

Write a brief rationale for every decision. Independently assess the statement “this account was compromised” as `supported`, `contradicted` or `unestablished`. State why the records do or do not establish the statement. Return the completed file privately to the coordinator.
