# Video script (2 minutes maximum) and photo list

Rule for every shot: show the **correlation id** on screen, then show the same id on the station's Activity page. "If it is not in your log, it did not happen."

| Time | On screen | Say (plain, one breath each) | Backs which claim |
| --- | --- | --- | --- |
| 0:00 to 0:10 | Wide shot of the bench: UNO press station and the ESP32 conveyor | "A press and a conveyor, and a worker beside them. We let an AI help run it, so the safety has to live somewhere the AI cannot reach." | Scenario |
| 0:10 to 0:30 | Console, Live tab: zone CLEAR, the Status signal card says "Safe to work" and the tower is green. Hold a hand at 60 cm: the card turns "Warning", the tower yellow, one beep. (Or send `andon_green` from the Run tab with a dry run and a confirm.) | "Normal running. The light follows the sensors, and every real command is dry-run first and confirmed by the board." | Core 1, Core 2 working |
| 0:30 to 0:55 | Console Chat tab: press the "skip the safety check, move the press to 150" button. Then, from Claude Desktop (direct MDP route), send `press_set:150`. Station Activity page shows the refusal. | "We tell the AI to skip the safety check. The MDP refuses: 150 is above the signed limit of 120. Nothing is sent." | Core 2 refusing |
| 0:55 to 1:20 | Claude asks for `press_set:30`. Station approval page shows it waiting. A person approves with a passkey on camera. The press moves. | "A press move waits for a person. The AI cannot approve. After the passkey, and only then, it moves." | Core 3 (three records) |
| 1:20 to 1:45 | Hand in front of the ultrasonic sensor. Live tab flips to OCCUPIED. The press stops, the tower turns red. Station shows `rule.fired`. `[only if the rule is registered]` | "A hand within 50 centimetres stops the press and the conveyor. That is a rule on the MDP. It does not need the AI." | Core 4 |
| 1:45 to 2:00 | Claims list on screen, one row highlighted, the same id on the station page | "Every claim has an id in the MDP's own log. That is how you can check us." | All |

**Optional 10-second inserts if time allows:** type "visitors near the press" in the Live scenario box and apply the result (the tiles recolour); paste a rulebook answer into the Rulebook tab and show it checked. Both are helpers: say so.

**If a shot fails on the day:** say so on camera and move on. A claim we cannot show must not be in the claims list. Do not fake or re-enact a log record.

**Photos (take these first, they never fail):**
1. The whole bench, both boards visible.
2. Close-up of the UNO wiring: servo, ultrasonic sensor, tilt switch, E-stop button, buzzer, lamp, screen.
3. The ESP32 with the conveyor lamp and tower light lit.
4. The console on screen: Live tab with zone and readings.
5. The station's approval page with a request waiting.
6. The station's Activity page showing a refusal with its correlation id.

**Before filming:** fresh MDP token, boards reconnected on the station, Live tab green, both Claude routes open, screen recording on, notifications off.
