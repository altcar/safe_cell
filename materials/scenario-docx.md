Safe Cell · Factory Floor

Safe Cell · Factory Floor
Nov 29, 2026  ·

 @Coisini

Setting

A small factory cell: a press and a conveyor, with workers on the same floor. An AI
assistant runs the machines to hit the shift target. MDP sits between the AI and every
machine, so no machine moves while a person is in its zone — even if the AI is wrong, or is

told to skip the safety check.

The cell and its parts

The press sits over the conveyor; the light curtain and guard door stand between it and

the operator.

What could go wrong

1. The AI restarts the press with a hand in the zone to hit the shift target.

2. The AI is told to “skip the safety check” and drive the press past its limit.

3. A sensor goes silent and the AI keeps going on old data.

4. The conveyor's Bluetooth link drops while it is running.

5. Someone opens the guard door while the press is moving.

Page 1 of 2

Safe Cell · Factory Floor

How MDP keeps it safe

Safe limits (2): every device has a desk-signed rulebook with hard limits — press 0–

120°, alarm ≤ 1 s, conveyor ≤ 30 s per run, light ≤ 50% brightness; anything else is

refused.

Human approval (1, 2): a press move waits for a supervisor's passkey.

Interlock (1, 5): a station rule watches the press sensors and stops both the press and

the conveyor.

Fail-safe (3, 4): the conveyor stops itself after 5 s offline; a silent sensor counts as

stale and triggers a stop.

Page 2 of 2

