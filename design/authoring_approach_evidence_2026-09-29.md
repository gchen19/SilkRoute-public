# Authoring approach — the evidence so far (2026-09-29)

**Purpose.** Several agents have spent months improving the schematic and PCB pipelines, each lane measured *against the pipeline itself* (goldens, lex, "searched vs rec"). This note puts every blind, human-proxy comparison in one table so the next approach is chosen from data. Tracking: #1792. Raw data for the newest rows: `experiments/authoring_ab_1792/`.

## 1. The ledger — every blind comparison against a human or agent-drawn reference

| source | what was compared | who won | notes |
|---|---|---|---|
| #1718 factorial census (2026-09-23) | shipped (rec) vs hand-reference placement, 2 blind judges | **> 7 parts: hand 9 / rec 0**; ≤ 7 parts: rec 14 / hand 4 | placement dominates on IC sheets; hand placement halves HARD |
| #1735 slice 1 / 2, #1743 rounds 3 / 4 | lex- or model-searched placement vs hand reference | **hand 8/1, 8/3, 7/0, 5/2** (searched/hand 1/8, 3/8, 0/7, 2/5) | no search round has ever beaten the hand reference |
| #1743 round 5 | searched vs hand | hand 8 / 1 | model v3 + lens guard; both fooled together |
| #1792 round 1 (9–13 parts) | agent writing KiCad directly vs `build_project` + `autoroute` | **agent** on 555 and LMR33630, schematic and PCB | agent ~30 min / ~250 k tokens per circuit, tool ~5 min |
| **#1798** (40–42 parts) | agent alone (A) vs MCP one-shot (B) vs agent driving the MCP (C) vs agent placement + autorouter (D) | **agent alone 10/10 pairs** (9 unanimous) | C > B on all 4 pairs; one-shot refused a quad op-amp, made a 240 mm board |
| #1798 supplementary D2 | hand routing vs autorouting, same agent placement, same pours | **1–1**: router wins the analog board, hand wins the dense QFN-56 board | the router is the one stage that holds its own |
| #1798 re-judged without Fable (#1810 amendment 1) | the same 18 pairs, Opus + Sonnet + Haiku panel | **18 / 18 majority verdicts reproduced** | no evidence of Fable self-preference |
| **#1810** arm E (agent layout, MCP mechanics) vs agent alone — Fable, Opus, Sonnet | 2–3 circuits × 2 modalities per caller | **agent alone 14 / 14 cells** (11 unanimous, 2 at 2–1, 1 by fab veto where judges preferred E) | the MCP's mechanics layer still costs quality |
| #1810 E vs the MCP's automatic pipeline (C, B, Br) — Fable, Opus, Sonnet | 18 cells | **E 17 / 18** (the one loss is a fab veto) | agent layout beats automatic layout inside the same pipeline |
| #1810 Haiku 4.5 as the caller | A, E, B on 2 circuits | agent alone fails outright (no wires / 1 of 40 parts); E gets the afe4ch schematic right (beats B 3–0) but no usable board; B beats Haiku-alone | for a weak caller the automatic one-shot is the only path that finishes |
| **#1810 scale** — daq_node, 89 parts, 4 layers | A, Br, E, D2 | schematic **A**; PCB **D2 (agent placement + autorouter) beats hand routing 3–0** | at this size routing should be delegated |

## 2. The instrument problem: the internal ruler cannot see what judges see

| source | finding |
|---|---|
| #1718 | lex agrees with judge consensus on **10 of 17** decided pairs (chance) |
| #1735 | production / eyeball / ink lenses vs judges over 54 pairs: **0.48 / 0.50 / 0.48** (chance) |
| #1735 slice 2 | lex search reached 0 lethals, and judges preferred what already shipped **17 / 9** |
| #1743 | the preference model's edge over the lens is not significant (McNemar p = 0.14–0.51); optimising any single ruler gets reward-hacked |
| #1639 | the hand references score **162 LETHAL / 108 HARD** under the production ruler |
| #1792/#1798/#1810 | across 32 decided schematic pairs with gross differences, lex picks the judges' winner **23 / 32 (72 %)** — it tracks gross differences, not the subtle ones a placement search needs |
| #1793 | one concrete reason: a supply rail with T-taps and junction dots is priced LETHAL `wire_through_foreign_pin`, so the selector is steered *away from* the most standard drawing idiom |

Consequence: every lane verdict that was decided by lex alone is weak evidence in *either* direction. That includes #1636 (maze router rejected, lethal 16→39), #1637 (IC symbol synth "worse", lethal 7→42) and #1642 (tscircuit rejected). Those components were judged by a ruler that also calls the hand references lethal. They deserve a blind-judge re-test before being treated as settled.

## 3. PCB side

| source | finding |
|---|---|
| #1457 / #1451 | no routing engine wins every board; `best` = run both, keep the fab-legal winner |
| #1720 | per-placement nuisance (3–8 unconnected) ≫ lever effects (< 1.3) — single-placement verdicts are coin flips |
| #1722 | picking among nuisance placements *by a Freerouting probe* helps (8→3, 8→3, 4→3, 6→2 unconnected) |
| #1798 | the agent's placement beat every MCP placement; the MCP-driving agent abandoned `place_board` on afe4ch and locked its own floorplan; B's rp2040 board was 240 mm long because of #1804 (courtyards modelled symmetric about the footprint origin) |
| #1798 D / D2 | autorouting the agent's placement: fab-clean in 34–116 s on both boards; judged equal to hand routing overall (1–1) once pours matched |
| #1792 round 1 | recipe placement *did* put BOOT/VCC/FB parts on the right pins — encoded datasheet knowledge is real — but the board around it (outline, power copper, stitching) lost to the agent |

## 3b. Round 3 in one paragraph (#1810, `experiments/authoring_ab_1792/RESULTS_R3.md`)
For every capable caller the ordering was agent alone > agent layout + MCP mechanics > the MCP's automatic layout, schematic and PCB, with mixed-model judges. The one stage that beat the agent was routing at scale (89 parts, 4 layers: autorouted agent placement 3–0 over hand routing). Haiku 4.5 cannot author KiCad alone. Through the MCP it produces a correct schematic, but builds of 5–99 min and silent failure modes (#1821 fused nets with `ok: true`; #1824 plane layers routed over) stopped it from finishing a board.

## 4. What the evidence supports

1. **The layout judgement is the part the LLM already does well, and the part the pipeline does worst.** Placement dominates legibility (#1718), the agent beats every automated placement it has faced (#1718, #1735, #1743, #1792, #1798), and when an agent drives the MCP it gets its gains by *overriding* placement: explicit sheets, locked constraints, `draw`/`place` poses.
2. **The mechanics are the part the tools do well, and the part the agent pays most for.** Both rounds' hand agents spent most of their effort on `(extends …)` flattening, field-text rotation, the `/NET` sheet-prefix trap, zone fill and netlist checking. The MCP gets all of these right by construction: every MCP output was netlist-exact.
3. **Routing is the one heavy stage where automation holds its own at 40 parts.** It is weaker on dense 0.4 mm fan-outs on 2 layers.
4. **The internal ruler is not a usable objective yet** (§2). Any lane that optimises it will keep producing results the judges reject.

Round 3 confirms it across three caller models and adds the scale boundary for routing. That points to **approach B/C of #1792: the agent authors the layout; the MCP supplies geometry primitives, correct-by-construction emission, verification and routing.** It does *not* point to more selector levers on the autonomous path.

## 5. Proposed next steps (each is a measurable experiment, not a rewrite)

1. **Adopt the agent as the standing baseline.** Any schematic- or placement-changing lane reports a blind comparison against an agent-authored arm (the `#1798` harness, arm A) in addition to "vs rec". Beating what already ships is not enough when the agent beats both.
2. **Arm E — "agent layout, MCP mechanics".** The agent supplies only *placement and wiring intent*: `place`/`draw` poses (#1203/#1556), explicit sheets, a locked board floorplan. `build_project` does the emission, net-name parity, ERC, pours and routing. Run it on the #1798 circuits and one new one. If E ≈ A at a fraction of A's tokens, that is the architecture. Arm C's friction list (`RESULTS.md`) is E's backlog: #1804, `subsystem` side effects, declined-pose reporting, per-sheet PWR_FLAG on signal nets.
3. **Fix the ruler before tuning against it:** #1793 first. Then re-judge #1636 / #1637 blind, on top of agent-supplied placement, where they could plausibly help.
4. **Make the defaults safe for a naive caller:** #1794 (stacked footprints), #1797 (parity), #1804 (header phantom), #1795 (stale server). Today a one-shot call produces the worst output the tools can make.
5. **Grow the ledger, don't re-argue it.** Add circuits to `experiments/authoring_ab_1792/` (4-layer, 80–120 parts, hierarchical) through the same pre-registered harness, and append rows to §1.
