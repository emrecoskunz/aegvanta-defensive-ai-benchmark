# Custody receipt for blinded development reviews

Follow the [annotation guide](annotation.md) when issuing the packet and receiving the two ratings. Record the packet and reference file SHA-256 digests at issuance. Keep the reference digest in the private custody record. Record a digest for each return at intake before either reviewer sees the other reviewer's ratings or the reference. Use distinct files even when the reviewers' answers agree.

After both returns are locked, the custodian runs this command from the source checkout with the four recorded digests.

```text
python -m experiments.case_review_receipt private/review-01/packet.json private/review-01/custodian-key.json private/review-01/reviewer-a.json private/review-01/reviewer-b.json --packet-sha256 PACKET_SHA256 --key-sha256 CUSTODIAN_SHA256 --first-sha256 FIRST_SHA256 --second-sha256 SECOND_SHA256 --source declared_human
```

The command verifies all four files and requires the reference items and available citations to match the issued packet. It outputs agreement between reviewers and reports whether each reviewer matched the reference decision, exact citation set and compromise judgment. Keep the resulting receipt and any subsequent adjudication in the private custody record.

Use `--source synthetic_fixture` for a scripted rehearsal. Real reviewer identity, prior exposure and independence require a separate record. The receipt excludes free-text rationales and the reference answers.
