# Changelog

What changed in each SilkRein release. The number is the version of the `silkrein`
bundle, which names one exact set of packages; how versions move is in
[`packages/VERSIONING.md`](packages/VERSIONING.md).

## [0.0.3] - 2026-12-26

Fixes two installs that could not start, and adds two ways to install.

**Alpha.** As for 0.0.2: tools can change in any release, and a passing check is not proof
that a board is right.

### New

- **A desktop extension** for the Claude app, chat and Cowork: `silkrein-0.0.3.mcpb`, below.
  It needs KiCad 10 and nothing else
  ([guide](https://github.com/gchen19/SilkRein/blob/main/docs/desktop_extension.md)).
- **An entry in the [MCP Registry](https://registry.modelcontextprotocol.io)**,
  `io.github.gchen19/silkrein`.
- **A tool profile `design`:** the tools to take one board from a description to fab files.
  `KICAD_MCP_TOOL_PROFILE=design`.
- **Every tool that works on files is a shell command:** `silkrein verify board.kicad_pro`,
  with exit codes for scripts and CI. `silkrein` alone still starts the server
  ([#875](https://github.com/gchen19/SilkRein/issues/875)).

### Fixed

- `mcp` below 1.22 is no longer accepted: the server did not start on 1.0.0
  ([#903](https://github.com/gchen19/SilkRein/issues/903)).
- A tool profile works in an installed copy. It stopped the server
  ([#950](https://github.com/gchen19/SilkRein/issues/950)).
- Pictures of schematics and boards no longer need poppler. It is still used where it is
  installed.
- `silkrein` with arguments no longer ignores them and exits 0
  ([#856](https://github.com/gchen19/SilkRein/issues/856)).
- A Mouser call that failed is an error, not a missing part. `price_bom_mouser` lists such
  parts in the new `not_checked`.
- An interrupted build no longer leaves a stale rule set behind, and the next build no longer
  takes its files for hand edits ([#895](https://github.com/gchen19/SilkRein/issues/895)). A
  land-pattern check can remove a wrong solder mask opening.
- A keep-out area with `allow_nets` builds without DRC errors on KiCad 10.0.4 and later
  ([#897](https://github.com/gchen19/SilkRein/issues/897)).
- Fiducials land inside the real board outline, and a feature that is off the board is
  reported ([#901](https://github.com/gchen19/SilkRein/issues/901)).
- More of the tools that place vias keep them clear of component holes
  ([#904](https://github.com/gchen19/SilkRein/issues/904)).

### Behaviour changes

- A check that the project sets to `ignore`, or lowers to `warning`, is no longer passed over:
  `design_review` reports the row as `partly_assessed`, `verify` says `clean: false`, and the
  fab package's DRC verdict is `incomplete`. The same for a custom rule that is silenced. There
  is no waiver yet ([#900](https://github.com/gchen19/SilkRein/issues/900)).
- With a keep-out's `allow_nets`, the zone in the board file is open and the rules file beside
  it bars the other nets. `autoroute` obeys that; a router started from KiCad reads only the
  zone.
- Ground stitching stays inside the real board outline, cutouts and arcs included.
- A few schematics come out in an earlier, cleaner arrangement
  ([#428](https://github.com/gchen19/SilkRein/issues/428)).

### Packages

All at 0.0.3, except `silkrein-firmware`, which did not change and stays at 0.0.2. The tools and their arguments are those of 0.0.2.

### Known limits

- Some checks pass on a faulty design; tracked in
  [#843](https://github.com/gchen19/SilkRein/issues/843).
- The scripts that set up Freerouting, the optional routers and openEMS are in the
  repository, not in the packages or the extension.

## [0.0.2] - 2026-12-26

The first release with code in it. The 0.0.1 packages on PyPI only held the names.

**Alpha.** Tool names, arguments and results can change in any release, and a passing
check is not proof that a board is right: see the known limits below, and review a design
yourself before you order it.

### What is in it

- `silkrein`, an MCP server with 264 tools for KiCad 10: schematics and boards from a
  circuit description, checks, placement and routing, part sourcing and generation,
  power, signal and antenna analysis, and fabrication output.
- The ten packages it is built from, each usable as a library: `silkrein-core`,
  `-parts`, `-analysis`, `-route`, `-schematic`, `-layout`, `-em`, `-firmware`, `-fab`
  and `-authoring`, all at 0.0.2.
- Python 3.11 or newer. KiCad 10 is installed separately.

### Changed

- The source tree said 0.1.0 before anything was published. It now carries the version
  that is on PyPI.
- `server_info` no longer reports the commit of the repository a virtual environment
  happens to sit in as SilkRein's own; an installed copy reports its version and no
  commit ([#892](https://github.com/gchen19/SilkRein/issues/892)).

### Known limits

- Some checks pass on a faulty design. A review that planted 251 faults chosen to find
  holes is tracked, finding by finding, in
  [#843](https://github.com/gchen19/SilkRein/issues/843).
- `KICAD_MCP_TOOL_PROFILE`, which serves a smaller set of tools, needs
  `KICAD_MCP_TOOL_GROUPS` to point at a copy of `evals/tool_groups.json` from the
  repository. Without it the server refuses to start under a named profile.
- The scripts that set up Freerouting, the optional routers and openEMS are in the
  repository, not in the packages. `list_corpus_parts` needs a checkout too.
- `silkrein` takes no command line arguments yet and ignores any it is given
  ([#856](https://github.com/gchen19/SilkRein/issues/856)).

[0.0.3]: https://github.com/gchen19/SilkRein/releases/tag/v0.0.3
[0.0.2]: https://github.com/gchen19/SilkRein/releases/tag/v0.0.2
