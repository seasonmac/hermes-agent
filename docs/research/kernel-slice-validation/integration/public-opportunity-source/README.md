# Historical Joplin controller experiment

The controller selected the source, thresholds, sample order and development work. This archive supports checks of ledger admission and replay for that scripted path. Participating agents had no planning or decision-making role in the experiment. The [protocol observation design](../../../2026-11-18-autonomous-app-discovery-scenario.md#validation) applies once the required infrastructure passes its own acceptance checks.

The collector read [one page of open Joplin issues](https://api.github.com/repos/laurent22/joplin/issues?state=open&labels=enhancement&sort=created&direction=asc&per_page=100&page=1), sorted oldest first and restricted to the [enhancement label](https://api.github.com/repos/laurent22/joplin/labels/enhancement). The two rule versions below sampled the same 100 issues on 2026-11-19. Both HTTP responses had the same body digest. Replay uses creation time with numeric issue ID breaking ties and selects the first eligible example in each branch.

## Recorded v2 rule and outcomes

[Version 2](rule-v2.json) was fixed after inspecting the v1 counterexample and before collecting author associations or task lines for this rule. A local engineering spike requires an open issue by a GitHub User, the enhancement label, at least three issue-level thumbs-up reactions, an author with OWNER, MEMBER or COLLABORATOR association and an explicit unfinished checklist item. The parser omits blockquotes, fenced code, HTML comments, completed items and the acknowledgment or placeholder patterns specified in the rule. The assigned scope is the first qualifying task line.

The [v2 snapshot](snapshot-v2.json) was recorded at 15:57:57 UTC. One of its 100 eligible issues qualified under the rule. The controller took the first example in each branch and recorded two decisions.

| Position | Source | GitHub issue ID | 👍 | Association | Observed decision evidence |
| --- | --- | --- | ---: | --- | --- |
| 1 | [#15, F-Droid](https://github.com/laurent22/joplin/issues/15) | 278123397 | 129 | NONE | **HOLD**. No qualifying task in the issue body. |
| 71 | [#10795, Accessibility: Comply with WCAG 2.2](https://github.com/laurent22/joplin/issues/10795) | 2436446773 | 4 | COLLABORATOR | **PASS**. First unfinished task calls for finding existing accessibility issues and linking them to the tracker. |

For #10795, a local inventory of related issue links is a concrete development deliverable. Publishing links to the upstream tracker would require separate authorization. The intake result establishes neither WCAG conformance nor demand for a standalone product.

## Historical counterexample

The [original rule](rule-v1.json) was recorded before reading issue values. It required the same baseline eligibility and three thumbs-up reactions. The [v1 snapshot](snapshot.json) was recorded at 15:42:43 UTC. Of 100 eligible issues, 23 met that threshold and 77 fell below it. Its deterministic examples were #15 (position 1, 129 votes, PASS) and [#3399](https://github.com/laurent22/joplin/issues/3399) (position 8, zero votes, HOLD).

The author of #15 asked about inclusion in F-Droid. F-Droid already distributes Joplin and notes differences from upstream releases. That made the v1 PASS poor evidence of current unmet demand. This counterexample prompted v2. Its secondary use to motivate v2 makes the new outcomes an in-sample demonstration. [Original issue](https://github.com/laurent22/joplin/issues/15) · [F-Droid package listing](https://f-droid.org/en/packages/net.cozic.joplin/)

## Evidence and replay

The [compressed raw HTTP body](raw-7c18e1a01bc3d6f0ecb9d31eead5f58ae8388ae9e286eca1bac68e7a389aa6c2.json.gz) came from a repeat read of the public endpoint. Its decompressed bytes match the response digest of each original fetch. The snapshots retain the HTTP date, ETag, GitHub request ID and all 100 projected rows, including stable IDs, titles, state, labels, identities, timestamps and issue-level reactions. V2 also retains the GitHub association, exact first eligible task line, and SHA-256 of each original issue body. Untrusted source text is evidence only.

| Input | SHA-256 |
| --- | --- |
| Rule v1 file bytes | `6e28b54841059b8313fb87efa27fbb8d1de231c4279558ba46f3bf8e978870dd` |
| Rule v2 file bytes | `0063a49708d4a001a6ee193f61022d45b2f2efd02f04787d1095bff628f8ccfe` |
| Original HTTP response body, both versions | `7c18e1a01bc3d6f0ecb9d31eead5f58ae8388ae9e286eca1bac68e7a389aa6c2` |
| V1 snapshot payload | `1d8710db997f74841c10dbdac47f7320bbfb5594324b145c92f2c95dc1a49be0` |
| V2 snapshot payload | `aac7cb4db29b229b021317e839ec73163ebe80000f55df8fdabccc3310e51a59` |

Snapshot and record hashes use compact key-sorted UTF-8 JSON with unescaped Unicode. Replay verifies the envelope and rule digests, hashes the decompressed response and independently reconstructs the projection of every row when the sibling archive is present. Hashes establish consistency with these recorded bytes. GitHub issues may change, and GitHub supplied no archive signature.

## Controller admission and replay

The [recorded CLI result](acceptance.json) comes from the live capture. SQLite recorded one completed local development attempt for #10795. The [resulting Python zipapp](development.pyz) contains the work item and a four-link accessibility inventory from this page. The index searches issue titles and labels for accessibility, WCAG, screen reader, keyboard or focus. These are candidates for individual review. For #15 the controller submitted its HOLD decision to the same admission method and received `opportunity_pass_required`. The ledger recorded zero development steps, attempts and starts for that opportunity.

From the Hermes checkout with the adjacent collaboration runtime, replay offline using Python 3.11–3.14. Running this command again against the same ledger returns the same recorded decision and artifact. Run the archived zipapp with `python development.pyz` to print the admitted work item. Adding `--related` prints the local candidate index.

```sh
case_dir=docs/research/kernel-slice-validation/integration/public-opportunity-source
run_dir="$(mktemp -d)"
PYTHONPATH=../collaboration-runtime/src python -B -m collab_runtime --database "$run_dir/intake.sqlite" opportunity-intake --replay "$case_dir/snapshot-v2.json"
```

Kernel admission checked the most recent recorded evidence for a given opportunity. The sampler refreshed only opportunities selected in the pair.
