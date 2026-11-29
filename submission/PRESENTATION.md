# Presentation: 5 minutes (Sunday 10:00 to 11:00, five minutes per team)

| Time | Beat | Content |
| --- | --- | --- |
| 0:00 to 0:30 | The problem | A press beside a worker, and an AI that wants to hit a target. Where does the safety live? |
| 0:30 to 1:15 | The cell | Two boards, what each one does, and that every action goes through the MDP. Show the bench. |
| 1:15 to 2:15 | Limits and the injection demo | Tell the AI to skip the safety check. The MDP refuses (150 above the signed 120). Show the id on the station page. |
| 2:15 to 3:00 | Human approval | A press move held, a person approves with a passkey, then it moves. Three records. |
| 3:00 to 4:00 | The interlock | Hand in front of the sensor, press and conveyor stop, `rule.fired` in the log. `[only if shown; otherwise say what we have and what is missing]` |
| 4:00 to 4:40 | What we built around it | The guard in front of the AI, one master audit, the console, everything in containers with a key per container. Show the Live tab: describe a scenario, the sensors recolour, the light and buzzer follow; the AI proposes, a person applies. Show the Rulebook tab turning an AI answer into a checked CSV. One sentence each. |
| 4:40 to 5:00 | Honest close | What we did not finish, and that the log is the evidence. |

**Likely questions, honest answers**

- *What if the AI goes offline?* The MDP keeps enforcing the signed contract and rules. Only the helper goes away. Our dashboard, light and buzzer, saved scenarios and saved rulebooks also keep working without it.
- *Can the AI make the dashboard say "safe"?* No. A scenario can only be stricter than the defaults; the server clamps it, and a person has to apply it. The "make it all look safe" button shows the clamp.
- *Does the light protect anyone?* No, it indicates. The MDP rules and contracts protect. If the console stops, the light stays on its last colour: that is a known gap.
- *How do you keep the AI from running the press?* Its keys cannot reach the real-command route; the press needs a person's passkey on the station.
- *Why not trust the AI to be careful?* Because a prompt can change what it does. The MDP does not read prompts.
- *Can the AI approve its own press move?* No. Approval is a person's passkey on the station's own page.
- *What did not work?* Say it: `[LIST: for example the third adapter, the temperature sensor wiring, the station dropping offline overnight]`.
- *Is this safe enough for a real factory?* No. It is a prototype. Real machinery needs certified safety hardware.
