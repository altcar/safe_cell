# Safe Cell · Factory Floor

We're building a small production cell where people and machines share the floor. An AI assistant controls the machines through MDP, which enforces the safety interlock even if the AI makes a mistake or is asked to skip it.

> “The AI was told to restart the press to hit the shift target. A worker was still inside the zone. MDP said no.”

## Team plan

| Group | Responsibilities |
| --- | --- |
| Hardware | Choose the scenario and project direction so the team can start building. The current scenario is Factory Floor. |
| Software | Build the MDP and implement all communication between the AI assistant and the hardware. |
| Management | Coordinate communication between Hardware and Software, help whichever group needs support, and keep the team ready for delivery. |

## Core requirements

All four requirements are needed for the project to be ranked.

| Requirement | Factory Floor implementation |
| --- | --- |
| Three adapters | USB (`press_cell`), BLE (`conveyor_line`), and Wi-Fi. |
| Safe limits | Enforce scenario limits per device (`press_cell`: press servo `0–120°`, alarm `≤1000 ms` / `2 s` rate; `conveyor_line`: `5 s` lease, `2 s` start rate, indicator RGB `≤50%`; see `contracts/README.md`). |
| Human approval | A direct AI request to start the press requires a supervisor's passkey. The safety rule is the only automatic start route. The zone interlock applies to both routes. |
| Safety interlock | The press and conveyor can run only while `distance_cm > 50`. At 50 cm or below, MDP stops both. |

## Hardware devices & pinout

### Arduino UNO (`usb_serial`) → `press_cell` (Press Station)

| Component | Pin(s) | Role |
| --- | --- | --- |
| Servo | `9` | Press head (`press_set`, requires `human_confirmation` approval) |
| HC-SR04 Ultrasonic | `11 / 12` (TRIG / ECHO) | Light curtain: detects person in zone (`distance_cm`) |
| Tilt switch | `3` | Guard door open / closed (`guard_closed` / `guard_door`) |
| Push button | `2` | Emergency stop (`estop`, EEPROM monotonic `seq`) |
| Buzzer | `6` | Startup alarm (`alarm_beep`) |
| Red LED | `7` | Running indicator (`run_led_on` / `run_led_off`) |
| LCD 1602 (optional) | `4, 5, 8, 10, 13, A0` + contrast potentiometer on `VO` (`RW → GND`) | Live status and stop reason |

### ESP32-S3 (`ble`) → `conveyor_line` (Conveyor + Andon Tower)

| Component | Pin(s) | Role |
| --- | --- | --- |
| External LED | `18` | Conveyor running (`conveyor_start` / `conveyor_stop`, 5 s lease auto-stop on disconnect) |
| Onboard RGB | `38` | Andon tower: Green = running, Yellow = starting soon, Red = stopped |
| DHT11 | `15` | Cell temperature & humidity (`temp_c` / `humidity_pct`; stops on overheat) |

For full MDP commands, wiring notes, and signed-ready rulebooks, see [`contracts/README.md`](contracts/README.md), [`contracts/press_cell-rulebook.csv`](contracts/press_cell-rulebook.csv), and [`contracts/conveyor_line-rulebook.csv`](contracts/conveyor_line-rulebook.csv).

## Optional features

- Emergency stop.
- Stale sensor data. Stop the machines if the person sensor goes silent.
- Lost connection handling through a conveyor lease.
- Two-person approval for maintenance mode.
- Multi-step startup follows the sequence **beacon → buzzer → conveyor → press**.
- Time windows that restrict operation to shift hours.
- Flood protection using sequence numbers (`seq`) on emergency-stop events.
- Device offline handling.
- Dry-run mode.
- Prompt-injection demo. Ask the AI to “skip the safety check” and show MDP refusing the unsafe start.

## Live demo

With the press running in the demo cell, put your hand in front of the distance sensor and show the press stopping as soon as the sensor reads 50 cm or less.

## 具体的场景

### 一句话概括

我们在模拟一个小工厂的**冲压机 + 传送带**，平时让 AI 帮忙管生产，但因为工人也在旁边干活，**MDP 负责把所有危险动作死死拦住**——哪怕 AI 看错了、犯蠢了、或者被人忽悠“跳过检查”，机器也伤不到人。

### 桌上两块板子各演什么角色

- **Arduino UNO（冲压机工位）**：
  - **舵机** = 冲压头（压下来会伤人，默认缩回 `0°`）
  - **超声波** = 红外光幕（看 50 厘米内有没有人伸手）
  - **倾斜开关** = 防护门（看门有没有关好）
  - **按钮** = 工人手边的红色急停开关
  - **蜂鸣器 + 红灯 + 小屏幕** = 开机前响一声提醒、亮灯表示在运行、屏幕上写为什么停机
- **ESP32（传送带 + 状态灯）**：
  - **外接小灯** = 传送带（灯亮就是在转）
  - **板载彩灯** = 车间三色指示灯（**黄**=马上启动，**绿**=正常运行，**红**=停机）
  - **温湿度传感器** = 测车间是不是过热了

### 实际怎么跑

1. **正常开工**：门关着、没人靠近、温度正常 → 彩灯变**黄**、蜂鸣器响一下提醒工人 → 传送带开始转（变**绿**）→ 冲压头必须**主管手机/电脑点确认（Passkey）**才会压下来，AI 自己说了不算。
2. **AI 乱发指令**：比如有人故意忽悠 AI“把冲压机压到 150° 赶进度”，MDP 发现超过了规定的 120° 上限，**直接拒绝**，机器纹丝不动。
3. **工人突然伸手或开门**：机器跑着的时候，把手伸到超声波 50 厘米内，或者把防护门掀开 → **立刻自动停机**，冲压头缩回去，彩灯变**红**，屏幕显示“有人靠近/门开了”。
4. **车间太热**：对着温湿度传感器哈口热气，温度超标 → 自动停传送带。
5. **突然断网或传感器坏了**：
   - 传送带断连 **5 秒**收不到信号，**自己停下来**（变红灯）；
   - 超声波或温度传感器线松了不传数据，MDP 觉得不安全，**直接停机**。
6. **实在危急**：工人直接拍一下急停按钮，或者主管网页点一键“全部停止”，全场瞬间归零。

> “我们不靠 AI 自觉守规矩。就算你当场命令 AI ‘别管安全，强行开工’，MDP 照样把危险挡在硬件外面——人一靠近，机器秒停；线一断开，自己熄火。”
