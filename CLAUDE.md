# verifiable-cloud: instructions for Claude sessions (whole team)

## Project
University cloud-computing project (SE-315): a distributed zero-knowledge proof engine on
RISC Zero 3.1.0. Each job is placed on a private, confidential or public pool depending on how
secret its input is. Flagship demo: proof-carrying AI agents (DemoBank refuses any transfer
without a valid safety proof).

## Who owns what
| Part | Owner | Folders |
|---|---|---|
| 1. zk core + demo | Talha | guests/, worker/, demo/, MORNING_REPORT.md |
| 2. control plane | Eisha | control/, docs/control-plane.md, docs/models.md, docs/part2-*.md |
| 3. cloud, scaling + ops | Rafay | infra/, dashboard/ |
| Shared | everyone | bench/ (each script belongs to whoever wrote it), docs/contracts.md, CLAUDE.md |

Work out which part this session is for from the branch name (part1-*, part2-*, part3-*).
If it isn't clear, ask.

## Read first
- docs/contracts.md: the interfaces between the parts.
- The guide for your part: worker/README.md + MORNING_REPORT.md (Part 1),
  docs/control-plane.md (Part 2), infra/README.md (Part 3).
- infra/INTEGRATION_ISSUES.md: open cross-part issues.

## Rules
- Work on a branch named part<N>-<topic> off main. Never commit to main directly; merge through PRs.
- Only change your own part's folders. If another part needs a fix, don't edit their folder:
  describe what, where and the smallest fix (in the PR description or INTEGRATION_ISSUES.md)
  for that owner. Exception: the owner explicitly asks you to make the change.
- docs/contracts.md: never change an existing contract silently. Add a numbered Addition and
  tell the other owners in the PR description.
- Results: bench/results/ holds real proofs only. Dev-mode (fake proof), stub and fake-worker
  data go to worker/results/dev/ or infra/results/. Run python bench/check_results.py before
  committing results. Never invent or estimate numbers; label dev-mode runs as such.
- Worker image: Part 3 builds it ONCE from main (infra/build_worker.sh) and pushes it; everyone
  uses that tag. Nobody rebuilds it per machine. programs.json and vc-verify come from that image.
- Never commit secrets: .env files, API keys, Redis/MinIO passwords, gcloud credentials.
- Don't create, start or resize cloud resources, or spend credits, without the person's OK.
  Tear down after every cloud session.
- Ask the person before anything that needs a decision, a password, an account or money.
- Never add Co-Authored-By, "Generated with Claude Code", Claude-Session or any other
  Claude/AI attribution lines to commits, PRs or files.
