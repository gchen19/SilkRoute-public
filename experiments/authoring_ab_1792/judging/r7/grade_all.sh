#!/bin/bash
cd ~/tmp/judge_r7/arms
for c in rp2040_min afe4ch daq_node; do for a in $c/*/; do a=${a%/}; arm=$(basename $a); [ -f $a/_eval/summary.json ] && continue; echo "== grading $c/$arm"; PYTHONPATH=~/SilkRoute/kicad_mcp ~/SilkRoute/kicad_mcp/.venv/bin/python ~/SilkRoute/experiments/authoring_ab_1792/harness/evaluate.py $a $c ~/SilkRoute/experiments/authoring_ab_1792/specs/$c.spec.json > $a/evaluate.log 2>&1; tail -n 1 $a/evaluate.log | cut -c1-200; done; done
