# Safe Cell: a press and conveyor cell where a person works beside the machine

**Setting.** A small factory cell. A press stamps parts, a conveyor feeds it, and a worker loads the conveyor by hand, within arm's reach of the press. An AI assistant helps the supervisor run the cell. The danger is plain: the press can hurt someone, and an AI under pressure to hit a shift target is the wrong thing to trust with that decision.

**What we built.** Two boards, each signed into the MDP with its own limits.

- **Press station** (Arduino UNO, USB): a servo as the press head, an ultrasonic sensor as the light curtain, a tilt switch as the guard door, an emergency-stop button, a buzzer, a run lamp and a status screen.
- **Conveyor and andon tower** (ESP32, Bluetooth): a conveyor lamp, a three-colour tower light, and a temperature and humidity sensor.
- Around them, our own software: a guard that checks every AI request, a master audit log, and a web console. The console shows the four sensors against a scenario (a visitor tour, a hot afternoon), drives a status light and buzzer (green when safe, yellow in a warning, red with a beep every 2 seconds in danger), and turns an AI's answer into a checked rulebook. The AI can only suggest: a person confirms every command, applies every scenario and submits every rulebook. If the AI goes offline, the MDP, the sensors, the light and the dashboard keep working.

**What could go wrong, and what stops it**

1. **The AI is told to skip safety and push the press.** The signed contract limits the press to 0 to 120 degrees and one move every 2 seconds. Anything outside is refused and nothing is sent.
2. **The AI starts the press by itself.** Every press move waits for a supervisor to approve it with a passkey. The AI cannot approve.
3. **A hand reaches in.** If the light curtain reads 50 cm or less, or the guard door opens, a rule on the MDP stops the press and the conveyor. The rule runs on the MDP, so it works even if the AI is offline. `[CONFIRM: rule registered and shown firing, else delete this item]`
4. **The link to the conveyor drops.** The conveyor needs its lease renewed every 5 seconds or it stops itself, and one run cannot last more than 30 seconds.
5. **A sensor goes quiet.** A stale reading fails safe to stopped. `[CONFIRM: telemetry.stale shown, else delete this item]`
6. **A warning lamp is set too bright.** The indicator light is capped at 50 percent.

**What the log shows.** The claims list cites records the MDP wrote itself: a beep over 1000 ms and a colour over 50 percent both refused with nothing sent; press moves held for a person, approved, and only then sent; commands that worked on two different adapters (USB and Bluetooth). `[CONFIRM: third adapter (Wi-Fi) shown, or say here that it was not available]`

**What we did not do.** This is a prototype, not a certified safety controller. The MDP checks how old a reading is, not whether it is true. `[ADD any requirement above that the log does not show]`
