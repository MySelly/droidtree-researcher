# DroidTree Researcher

A Python CLI application that helps Android developers **discover, evaluate, analyze, and safely synchronize** compatible Android development resources — device trees, kernels, vendor trees, and ROM projects — for a given device codename.

DroidTree Researcher is designed as an Android development **research assistant**, not just a GitHub search tool. It explains every trust classification, confidence score, Android version claim, and dependency link, and it distinguishes verified facts from inferences and estimates.

## Status

All 12 development stages are implemented:

- [x] Stage 1 — CLI foundation
- [x] Stage 2 — GitHub repository discovery
- [x] Stage 3 — Repository evaluation and scoring
- [x] Stage 4 — Android version detection
- [x] Stage 5 — Device tree / kernel / vendor analysis
- [x] Stage 6 — Dependency relationship detection
- [x] Stage 7 — Branch selection
- [x] Stage 8 — Local manifest generation
- [x] Stage 9 — Safe repository synchronization
- [x] Stage 10 — ROM research
- [x] Stage 11 — Reports and SQLite history
- [x] Stage 12 — Tests, documentation, and polish

## Requirements

- Python 3.12+ (tested on 3.14)
- [uv](https://docs.astral.sh/uv/) for environment management (or any Python venv with pip)
- `git`
- Optional: `GITHUB_TOKEN` environment variable to raise GitHub API rate limits
- Optional: Android's `repo` tool on `PATH` (only needed for `droidtree sync` without `--dry-run`)

## Installation

```bash
cd droidtree-researcher
uv sync
uv run droidtree --help
```

Run the CLI through `uv run droidtree …`, or activate the environment with `source .venv/bin/activate` and call `droidtree …` directly.

## Quick Start

```bash
# 1. Inspect configuration and data paths
droidtree info

# 2. Discover and evaluate repositories for a codename
droidtree search garnet
droidtree search garnet --explain

# 3. Inspect Android version support of one repository
droidtree versions LineageOS/android_device_xiaomi_garnet

# 4. Analyze build files of a device tree, kernel or vendor repo
droidtree analyze LineageOS/android_device_xiaomi_garnet

# 5. List branches and save a per-repository branch choice
droidtree branches LineageOS/android_device_xiaomi_garnet --select lineage-24.0

# 6. Detect kernel/vendor/hardware dependencies and match discovered repos
droidtree dependencies LineageOS/android_device_xiaomi_garnet

# 6b. Or configure interactively in a menuconfig-style terminal UI.
#     With no codename it opens a start/help screen where you can pick a saved
#     configuration or enter a new device codename.
droidtree menuconfig
droidtree menuconfig garnet --device-tree LineageOS/android_device_xiaomi_garnet
droidtree manifest garnet --config ~/.droidtree/configs/garnet.config.json

# 7. Generate a validated local_manifest.xml (reviewable, never silently overwritten)
droidtree manifest garnet --device-tree LineageOS/android_device_xiaomi_garnet
# Choose repositories / branches explicitly if an inferred match is not what you want:
droidtree manifest garnet \
  --device-tree LineageOS/android_device_xiaomi_garnet \
  --project vendor/xiaomi/garnet=TheMuppets/proprietary_vendor_xiaomi_garnet \
  --branch LineageOS/android_kernel_xiaomi_sm7435=lineage-24.0

# 7b. Auto-clone all manifest repositories with progress bars (no repo tool needed)
droidtree clone garnet --workspace /path/to/checkout --dry-run
droidtree clone garnet --workspace /path/to/checkout

# 8. Safely inspect a repo workspace and sync (start with --dry-run)
droidtree sync garnet --workspace /path/to/android/workspace --device-tree LineageOS/android_device_xiaomi_garnet --dry-run
droidtree sync garnet --workspace /path/to/android/workspace --device-tree LineageOS/android_device_xiaomi_garnet

# 9. Research ROM compatibility (official support is checked on ROM support pages)
droidtree roms garnet

# 10. Generate JSON/HTML/TXT reports and save to SQLite history
droidtree report garnet --device-tree LineageOS/android_device_xiaomi_garnet
droidtree history
droidtree history 1 --format html --output /tmp/report.html
```

## Commands

| Command | Purpose |
|---|---|
| `droidtree info` | Show data paths, cache/report/manifest locations, whether `GITHUB_TOKEN` is set. |
| `droidtree search <codename>` | Search GitHub for device trees, kernels, vendors and other repos; classify and score them. Options: `--limit N`, `--refresh`, `--explain`. |
| `droidtree versions <owner/name>` | Detect target Android version, branch versions, maintenance status and outdated/abandoned state. Options: `--branch`, `--max-branch-lookups`, `--refresh`. |
| `droidtree analyze <owner/name>` | Version detection plus technical profile from build files (SoC, architecture, kernel references, ROM flavor, modules, proprietary files). Options: `--branch`, `--max-branch-lookups`, `--refresh`. |
| `droidtree branches <owner/name>` | List branches with Android versions and latest commits; save/clear/pick a branch selection. Options: `--select BRANCH`, `--pick`, `--clear`, `--limit N`, `--refresh`. |
| `droidtree dependencies <owner/name>` | Parse `*.dependencies`, kernel source paths, `inherit-product` paths and GitHub URLs; match against discovery results. Options: `--branch`, `--codename`, `--no-search`, `--refresh`. |
| `droidtree manifest <codename>` | Build and validate `local_manifest.xml`. Options: `--config PATH`, `--device-tree`, `--branch owner/name=branch`, `--project path=owner/name`, `--exclude path`, `--output`, `--print`, `--force`, `--verify-branches/--no-verify-branches`, `--limit`, `--refresh`. |
| `droidtree sync <codename>` | Inspect an Android Repo workspace, install the local manifest with approval, and run `repo sync`. Options: `--workspace`, `--config`, `--device-tree`, `--branch`, `--project`, `--exclude`, `--yes`, `--dry-run`, `--verify-branches/--no-verify-branches`, `--limit`, `--refresh`. |
| `droidtree menuconfig [codename]` | Kernel-style interactive TUI (`curses`) to configure the device tree, dependency repositories and branches, then save a `.config`-like JSON and generate the local manifest. Omit `<codename>` to start at a help/start screen listing saved configs and an "Enter a device codename…" option. Options: `--config`, `--device-tree`, `--limit`, `--refresh`. |
| `droidtree clone <codename>` | Automatically `git clone` / update every repository of a manifest with progress bars. Uses `~/.droidtree/manifests/<codename>_local_manifest.xml` when present, or builds the plan from GitHub (or pass `--manifest PATH`). Options: `--workspace/-w`, `--manifest/-m`, `--config`, `--device-tree`, `--branch`, `--project`, `--exclude`, `--depth N`, `--dry-run`, `--yes/-y`, `--verify-branches/--no-verify-branches`, `--limit`, `--refresh`. |
| `droidtree roms <codename>` | Research ROM support and classify community builds, unofficial ports and related source repos. Options: `--limit`, `--offline`, `--refresh`. |
| `droidtree report <codename>` | Generate JSON/HTML/TXT reports and save to SQLite. Options: `--device-tree`, `--branch`, `--format json,html,txt,all`, `--output-dir`, `--offline`, `--save/--no-save`, `--limit`, `--refresh`. |
| `droidtree history [ID]` | List saved reports, or show one by ID. Options: `--codename`, `--limit`, `--format json/txt/html`, `--output PATH`. |

## How It Works

```
GitHub search ──► discovery ──► evaluation (classification + confidence)
                    │
                    ├──► versions  (branch names, build files, commit history)
                    ├──► analyze   (BoardConfig.mk, device.mk, AndroidProducts.mk, …)
                    ├──► dependencies (explicit *.dependencies, paths, GitHub URLs)
                    │        └──► match discovered repos / direct GitHub verification
                    ├──► branches  (commit dates, saved selections)
                    ├──► manifest  (validated local_manifest.xml)
                    │        └──► sync (workspace inspection + repo sync)
                    ├──► roms      (official support checks + unofficial classification)
                    └──► report    (JSON / HTML / TXT + SQLite history)
```

### Trust classification and confidence

Repositories receive one of four classifications, always with a reason:

1. **Official / Established Organisation** — owner is on the curated list in `core/organizations.py` (LineageOS, crDroid, Evolution X / Evolution-X-Devices, PixelOS, TheMuppets).
2. **Community Maintained** — a GitHub organisation not on the established list.
3. **Personal Port (less verified)** — personal GitHub account following Android repository naming.
4. **Unverified / Potentially Risky** — archived repositories, unclear ownership or non-Android naming.

Confidence is 0–100 and computed from explainable factors: ownership (+40 established org, +20 other org), standard Android naming (+15), recognised role (+10), activity recency (+15 / +8 / −5 / −15), archived (−30), fork (−10), age (+5), popularity (+5 max). Stars are deliberately a weak signal: popularity never promotes a classification or outranks an established organisation.

### Android version evidence levels

Version detection never confuses activity with version support:

1. **Verified** — explicit build variable (`TARGET_PLATFORM_VERSION`, `ro.build.version.release/sdk`) or branch-name inference corroborated by a build fingerprint.
2. **Inferred from branch name** — LineageOS (`lineage-N` → Android N−7), crDroid/numeric branches (`15.0`), Evolution X dessert codenames (`udc`, `vic`, `bka`, `cnb`), generic `android-15`/`a15`.
3. **Inferred from build file** — build fingerprint alone (warned as potentially stale; real repositories often keep old fingerprints after branch bumps).
4. **Estimated / uncertain** — version mentioned in commit messages.

`PRODUCT_SHIPPING_API_LEVEL` is reported separately as the device's original shipping API level — it is **not** the build target. Maintenance status uses commits on the selected branch (active ≤ 6 months, stale ≤ 12 months, abandoned > 12 months), not repository `pushed_at`; a recently pushed repo with only Android 14 branches is still flagged outdated.

### Dependency verification statuses

- **Verified (explicit)** — from `*.dependencies` JSON (`lineage.dependencies`, `crdroid.dependencies`, `evolution.dependencies`, …) or a GitHub URL in build files. Relative names (LineageOS/Evolution X style) resolve against the device tree's owner. Explicit repos not found by codename search are verified directly via the GitHub repository API; same-named repos under other owners are listed as candidates only and never assumed.
- **Inferred** — path conventions (`TARGET_KERNEL_SOURCE kernel/…`, `inherit-product vendor/…/device/…`, `hardware/…`) matched to discovered repository names, preferring same owner, then established orgs, then confidence.
- **Unresolved** — no discovered match; a suggested repository name is shown.
- **Shared platform** — AOSP/ROM shared files (e.g. `$(SRC_TARGET_DIR)/…`, `vendor/lineage/config/…`) are not device repositories and are excluded from manifests.

### ROM research

Official support is only claimed when the ROM's own support source lists the codename:

- LineageOS wiki device page (`wiki.lineageos.org/devices/<codename>/`)
- crDroid devices page (`crdroid.net/devices`)
- Evolution X devices page (`evolution-x.org/devices`)
- PixelOS download page (`pixelos.net/download/<codename>`)
- AOSP is treated as the base platform (no per-device support list)

A repository in an official ROM GitHub organisation is reported as an **indicator** (`Official organisation repo — support not independently verified`), never as proof. Personal device tree repos are labelled unofficial personal ports; non-official organisation repos are community-maintained; kernel/vendor/other repos are related source code.

## Menuconfig (Interactive Configuration)

`droidtree menuconfig` with no codename opens at a **help/start screen** (stdlib `curses`, no extra dependency). From there you can:

- open any saved configuration in `~/.droidtree/configs/*.config.json`,
- choose **Enter a device codename…** and type a codename (validation matches `normalize_codename`; letters, digits, `.`, `_`, `-`), which starts discovery and opens the configuration screen,
- open **Help** (`?`/`h` also works) or **Quit** (`q`).

`droidtree menuconfig <codename>` skips the start screen and loads/generates that device's configuration directly. Both forms require an interactive TTY.

While GitHub is searched (after choosing a codename) or branches/manifests are being fetched, the TUI stays active and shows a **Loading** screen with a spinner and the current operation instead of blanking the terminal or freezing silently. Quick actions render instantly; slow ones display the spinner until they finish.

**Mouse support:** if your terminal supports mouse reporting, click any entry on the start or configuration screen to select and activate it (open a submenu, run Save/Generate, select a device tree, etc.), click dialog buttons (`OK`, `Cancel`, `Yes`, `No`) to confirm, and use the scroll wheel to move the highlight or change the selected dialog option. Keyboard controls keep working alongside the mouse.

```
 .config - DroidTree Configuration (garnet) *  —  Main Menu
────────────────────────────────────────────────────────────────
 > Device tree: LineageOS/android_device_xiaomi_garnet  (branch: lineage-24.0)  --->
   Kernel dependencies (1)  --->
   Device tree dependencies (1)  --->
   Vendor dependencies (1)  --->
   Hardware dependencies (1)  --->
   Dependency report (3 rows)  --->
   Save configuration
   Save & generate local manifest
   Exit
────────────────────────────────────────────────────────────────
 Select the device tree repository. Changing it resets dependency slots for the new tree.
 ↑↓/jk Move   Enter Open/Select   Space Toggle   Esc/← Back   ? Help   s Save   q Quit
```

- **Device tree** — radio list `(*)` / `( )` of discovered device tree repositories, plus a **Branch** entry to pick any branch of the selected device tree (branches load when opened, with Android version and latest commit). Selecting a different repository first asks **which branch to take**; after choosing it, dependencies for that tree/branch are discovered again and the project lists are rebuilt (shown behind the loading screen).
- **Kernel / Device tree / Vendor / Hardware / Other dependencies** — separate checkbox lists `[x]` / `[ ]` per kind; `Space` includes or excludes a project. Unresolved dependencies with a suggested repository appear as disabled placeholder projects with branch `unset`; including one asks you to choose a branch first.
- **Project submenu** (`Enter` on a project) — toggle inclusion, choose **Branch** from a lazily loaded list (shows Android version, last commit date and subject), or choose an alternative **Repository** among discovered candidates. Selecting a repository immediately asks which branch to take from it.
- **Dependency report** — detected dependencies with verification statuses. `Enter`/click on a row opens the matching project so you can choose its repository and branch (including unresolved suggestions).
- **Save configuration** — writes `~/.droidtree/configs/<codename>.config.json` (a `DeviceConfig`: device tree, per-path repository, branch, enabled flag). When an existing config is loaded, any newly discovered projects missing from it are added automatically, so stale configs with zero enabled projects are repaired instead of saving empty project lists.
- **Save & generate local manifest** — saves the config and writes/updates the manifest XML. If an existing manifest differs, a **Yes / No** dialog asks whether to overwrite it; choosing No preserves the existing file.
- **Exit** — if modified, asks Yes / No / Cancel like `menuconfig`.

The saved configuration can be consumed non-interactively:

```bash
droidtree manifest garnet --config ~/.droidtree/configs/garnet.config.json
droidtree sync garnet --workspace . --config ~/.droidtree/configs/garnet.config.json
```

Explicit CLI flags (`--device-tree`, `--branch`, `--project`, `--exclude`) override the saved configuration. The UI state machine and text renderer live in `ui/menuconfig.py` and are unit tested without a terminal; `ui/curses_app.py` is the thin curses wrapper.

## Auto Clone (with Progress)

`droidtree clone <codename>` clones every repository in a manifest as a standalone git checkout — no initialized Android Repo workspace or `repo` tool required.

- By default it uses `~/.droidtree/manifests/<codename>_local_manifest.xml` when it exists; pass `--manifest PATH` to use another XML, or omit it / pass `--config`, `--branch`, `--project`, `--refresh` to build the plan from GitHub first.
- A dry run (`--dry-run`) prints the plan and changes nothing. Without `--yes` it asks for confirmation before creating directories. Existing unrelated files, non-git directories, or checkouts pointing at a different remote are reported as conflicts and block all cloning.
- Existing matching git checkouts are fast-forward updated (`git fetch` + `git merge --ff-only`); checkouts with uncommitted changes are skipped untouched.
- Each repository has its own Rich progress bar showing `git clone --progress` phases (counting/compressing/receiving objects, resolving deltas).
- Pass `--depth 1` for shallow single-branch clones (much faster and smaller for large Android/kernel/vendor repositories).
- The manifest `<remote>` uses `fetch="https://github.com"` (no trailing slash), so composed repository URLs are clean single-slash GitHub URLs.

## Safety Model

`manifest`, `sync` and `clone` are built around "never harm the user's tree":

- **Existing manifests are preserved** — if the target manifest exists and differs, the diff is shown and writing is refused (exit 1) unless `--force` is passed (`manifest`) or the user confirms / passes `--yes` (`sync`).
- **Workspace verification** — `sync` requires a directory containing `.repo`; the workspace path is resolved and destination paths cannot escape it.
- **Conflict detection** — planned paths are checked against existing git remotes, unrelated files, empty directories, the main manifest and other local manifests. Conflicts block all changes (no manifest writes, no sync).
- **Existing git checkouts** — matched by normalised remote URL; uncommitted changes only produce a warning (nothing is discarded). Wrong remotes or non-git directories are conflicts and are never modified.
- **Dry run** — `sync --dry-run` inspects and prints everything without writing files or executing anything.
- **Clone safety** — `clone` preflights every destination, refuses to touch unrelated directories or wrong-remote git checkouts, skips dirty checkouts instead of resetting them, and supports `--dry-run`.
- **No repository scripts** — DroidTree only invokes the local `repo sync -c <paths>` command (and `git clone`/`fetch`/`merge --ff-only` for `clone`). It never executes `vendorsetup.sh`, extraction scripts, or any script downloaded from a repository, and never passes destructive flags such as `--force-sync`.
- **Manifest validation** — repository names, destination paths, duplicate paths/repos and branch existence (when enabled) are validated before generation.

## Data, Cache and Rate Limits

By default data lives in `~/.droidtree/` (override with `DROIDTREE_HOME`):

```
~/.droidtree/
├── cache/                    # GitHub API responses and ROM web checks (TTL 1–24h)
├── research.db               # SQLite research history
├── reports/                  # <codename>_report.json / .html / .txt
├── manifests/                # <codename>_local_manifest.xml
├── configs/                  # <codename>.config.json (menuconfig configuration)
└── branch_selections.json    # saved per-repository branch choices
```

GitHub caching protects the small unauthenticated rate limits (search: 10 requests/min; REST: 60 requests/hour). Search responses are cached 1 hour, repository metadata 24 hours, branches/commits/raw files 6 hours. Set `GITHUB_TOKEN` for higher limits. Build files are fetched from `raw.githubusercontent.com` (not the REST quota) and the API token is never sent to that host. `--refresh` bypasses cache reads.

## Project Structure

```
src/droidtree/
├── cli.py                       # Typer app, command definitions
├── commands/reporting.py        # report + history commands
├── core/
│   ├── config.py                # data paths, Settings
│   ├── device_config.py         # menuconfig config I/O + plan integration
│   ├── cache.py                 # JSON file cache with TTL
│   ├── github.py                # HTTPX GitHub client (auth, retries, rate limits, raw files)
│   ├── discovery.py             # codename searches + repo classification
│   ├── organizations.py         # curated established-organisation registry
│   ├── evaluation.py            # trust classification + confidence scoring
│   ├── android_versions.py      # branch/version conventions
│   ├── selections.py            # persistent branch selections
│   ├── roms.py                  # ROM registry + official support checkers
│   └── sync.py                  # workspace inspection before repo sync
├── analyzers/
│   ├── repository_analysis.py   # makefile / Android.bp / proprietary / kernel parsing
│   ├── version_detection.py     # branch + build-file + commit version detection
│   ├── branch_selection.py      # branch listing with commits
│   ├── dependency_detection.py  # dependency extraction + matching
│   ├── manifest_generation.py   # validated local_manifest.xml generation/writing
│   ├── rom_research.py          # ROM support + repository classification
│   └── report_builder.py        # assembles ResearchReport from all stages
├── models/                      # Pydantic models per domain
├── reports/
│   ├── console.py               # Rich terminal renderers
│   ├── render.py                # JSON / TXT / HTML rendering helpers
│   └── templates/               # Jinja2 HTML and TXT templates
├── database/history.py          # SQLite history store
├── ui/
│   ├── menuconfig.py            # pure menuconfig state machine + text renderer
│   └── curses_app.py            # thin curses front-end
└── utils/
tests/                           # pytest suite (352 tests, no network needed)
```

## Development

```bash
uv sync
uv run pytest          # full offline test suite
uv run droidtree --help
```

Tests inject fake HTTP transports/clients and temporary directories; no test touches the network or the user's real home directory. Templates live in `src/droidtree/reports/templates/` and are loaded from the package directory.

## Limitations

- GitHub search is codename-based; kernel repositories named only after a SoC platform may not appear in search results, which is why explicit dependency references are verified directly via the GitHub repository API.
- Kernel/vendor inference depends on common Android naming conventions; unconventional repositories are reported as unresolved rather than guessed.
- Official ROM checks depend on the ROM projects' public websites and may be unavailable (reported as unverified rather than negative); results are cached for 6 hours.
- Confidence scores and version inferences are heuristic metadata-based assessments, not guarantees. Always review the generated manifest before syncing.

## License

MIT — see [LICENSE](LICENSE).
