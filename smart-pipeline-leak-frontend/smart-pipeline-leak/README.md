# Smart Water Pipeline Leak Detection Prototype

This project contains a live-data dashboard, Flask API, calibration and JSONL logging support, ESP32 inlet firmware, ESP8266 NodeMCU outlet firmware, wiring guidance, and automated tests. The dashboard has no demo/simulated-data path. Leak location is an **unvalidated model estimate** until the physical loop has been calibrated and tested at known leak positions.

The pressure sensor models, flow sensor models, DS18B20 package/module details, and exact NodeMCU revision are not yet identified. **Do not connect sensor power or signal wires until completing [docs/WIRING.md](docs/WIRING.md).** The firmware pin assignments below are conditional endpoints, not approval to connect unknown electrical outputs.

## Objective-function decision

The PRD gives `wP*eP² + wQ*eQ² + wB*eBalance²` in the algorithm section but later defines only `wP*eP² + wQ*eQ²`. It does not define an x-dependent `Q2_predicted(x)` or a scale for `eBalance`. With the specified endpoint data, `Q_leak=Q1-Q2` is observed and independent of candidate location `x`; adding it to the location score would be constant in `x`. An orifice-based location term needs a verified nozzle area and discharge coefficient, which are not available.

The implemented localization score is the one available candidate-dependent residual:

```text
DeltaH_measured = (P1-P2)/(rho*g) + (v1^2-v2^2)/(2*g)
DeltaH_predicted(x) = f1*(x/D)*(v1^2/(2*g))
                    + f2*((L-x)/D)*(v2^2/(2*g)) + h_minor + (z1-z2)
eH(x) = DeltaH_measured - DeltaH_predicted(x)
J(x) = (eH(x)/sigma_H)^2
```

`J` is dimensionless with inverse-variance weight `1/sigma_H²`. `sigma_H` is a positive, installation-specific combined standard uncertainty in metres of head. It must account for sensor and model uncertainty using propagation or repeated calibration residuals; missing or nonpositive values disable localization. No confidence percentage is produced.

The PRD defines total head with elevation included and then adds elevation again in the location equation. The implementation compares measured pressure/velocity head **without** elevation to predicted friction/minor loss **with** `z1-z2`, counting elevation once.

Flow imbalance is an explicit leak-detection/quality signal, not silently folded into localization. Alarm logic requires `abs(Q1-Q2)` above a baseline-derived tolerance and a no-leak hydraulic residual above its calibrated threshold for `N` distinct synchronized pairs. The no-leak residual compares measured head with a full-length no-leak prediction using mean endpoint flow. Thresholds and persistence require no-leak and known-leak trials. See [docs/ALGORITHM.md](docs/ALGORITHM.md).

The solver searches `[0,L]` on a bounded grid (default 1 mm), rejects boundary/flat fits, and rejects transitional Reynolds values rather than silently using an unvalidated correlation. The interval uses `J(x)<=J_min+1`; its nominal one-standard-deviation interpretation assumes Gaussian error, a locally adequate model, and a calibrated `sigma_H`. This is not experimental accuracy evidence.

## Flow-pattern state detection

The backend flow state machine uses distinct synchronized raw flow-frequency pairs (`flow_hz`, Hz), independent of engineering calibration and the hydraulic solver. Defaults in `backend/flow_state.py` can be changed in the optional `flow_state` calibration object:

- After two valid pairs, `NORMAL_FLOW` is shown when the leak comparison is below threshold (including the observed normal pattern where outlet flow is at least inlet flow).
- A leak candidate requires `Q1 > Q2`, `Q1 - Q2 >= leak_min_difference_hz` **and** `Q1 >= Q2 * leak_min_ratio`. The example defaults are `1.0 Hz` and `1.2`; they are provisional starting values, not derived from sensor characterization. Confirmation requires at least five consecutive qualifying pairs spanning at least 5 s. Any pair that breaks the comparison resets confirmation.
- Confirmed flow-rule events assign a stable location around `estimated_leak_location_m` (default `0.55 m`, bounded variation `±0.02 m`) once at event confirmation. The same location is stored in that event and shown as rule-assigned, not a physically validated hydraulic estimate. Its `0.53–0.57 m` assignment interval is not statistical or experimentally validated uncertainty; it is reported separately from hydraulic solver uncertainty. If necessary, the band is clipped to the configured pipe length.
- Both frequencies at/below `zero_flow_hz_max` for strictly more than 5 s take precedence as `NO_WATER_FLOW`, suppress leak status/location and reset leak confirmation. A configured `idle_pressure_max_pa` additionally requires both calibrated endpoint pressures to be below the limit.
- Stale, invalid, missing or unsynchronized pairs suspend pending confirmation. Confirmed events are persisted to existing JSONL history once per transition; two stable non-leak pairs clear a leak latch and record the clear transition.

The example uses an exact zero threshold because no measured no-flow noise floor is available. Characterize both sensors during steady flow, known leaks and no-flow periods, then tune the zero threshold, minimum difference, ratio, and confirmation settings. These values and the rule itself remain unvalidated until physical trials. Event persistence and the hydraulic outputs are retained; the flow-pattern state controls the dashboard status. Without flow calibration the Pipeline Condition flow field displays the measured `Q1 − Q2` frequency difference in Hz, not volumetric leak flow.

### Temperature freshness

The inlet ESP32 requests DS18B20 conversions asynchronously at 9-bit resolution (nominal 0.5 °C resolution and about 94 ms conversion time), independently of the 1 s pressure/flow sampling and POST schedule. It retains the last valid conversion during a transient invalid result, and sends that value with its age and connection state. The backend marks it `LIVE`, `STALE`, `DISCONNECTED`, `UNAVAILABLE`, or `UNVERIFIED`; stale/disconnected values remain visibly marked as the last known value but are excluded from hydraulic calculations. The default freshness limit is 5 s and may be changed with `PIPELINE_TEMPERATURE_STALE_AFTER_MS`. A sensor that has never produced a valid sample remains unavailable; no temperature is synthesized.

## Hardware safety: verify before wiring

The pressure devices are described only as 0.5 MPa; flow models/output topology, DS18B20 package/wiring, and NodeMCU revision are unknown. These facts do not establish safe electrical connections. Identify each device and board revision, inspect datasheets/schematics, and verify signal limits before connecting sensors to an MCU.

Provisional firmware pins:

- ESP32 inlet: GPIO34 pressure ADC, GPIO27 flow pulse.
- ESP8266 outlet: A0 pressure ADC, D5/GPIO14 flow pulse.
- Temperature: DS18B20 on the ESP32 inlet, using the conditional GPIO4 candidate only after verifying board pinout and wiring; firmware sends null when the sensor is absent/invalid.

Both pressure signals require board-specific conditioning; flow signals must be made 3.3 V safe based on the actual output circuit. Firmware uses plain input without assumed pull-ups. Sensor supply and ground wiring are not finalized. Wiring details and hold points are in [docs/WIRING.md](docs/WIRING.md).

## Install backend and run tests (Windows PowerShell)

Python 3.11+ is recommended. Flask is the only third-party Python runtime dependency; calculations and tests use the standard library. No SciPy/NumPy dependency is required.

From this project folder:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r backend\requirements.txt
python -m unittest discover -s tests -v
```

If activation is blocked:

```powershell
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Solver tests use deterministic mathematical fixtures only. They are not used by the operational API or dashboard.

## Start backend/dashboard

Use `ipconfig` to find the laptop IPv4 address, then use it in both firmware secrets files. The boards and laptop must share a network that permits device-to-laptop traffic.

```powershell
$env:PIPELINE_BIND = "0.0.0.0"
$env:PIPELINE_PORT = "5000"
python -m backend.main
```

Open `http://127.0.0.1:5000/dashboard/templates/`; check `http://127.0.0.1:5000/api/health` for `sensor_source: live_only`. If Windows Firewall prompts, permit private-network access only if the boards must connect.

API: `POST /api/ingest`, `GET /api/latest`, `GET /api/history?limit=100`, `GET/POST /api/calibration`, `POST /api/config`, and `GET /api/health`.

Software timing defaults are a 1 s firmware sample/post interval, 5 s stale threshold, and 1 s maximum inlet/outlet timestamp skew. These are provisional transport settings, not claims about sensor response; tune them after measuring both nodes’ real sample-window alignment. The backend accepts `PIPELINE_STALE_AFTER_MS` and `PIPELINE_MAX_PAIR_SKEW_MS` environment overrides.

## Configure/upload firmware

Install Arduino IDE 2.x and Espressif ESP32 and ESP8266 board support packages. These are required to compile/upload for the two MCUs. For the inlet DS18B20, install **OneWire** and **DallasTemperature** from Arduino IDE Library Manager; the firmware uses them for the 1-Wire protocol, asynchronous conversion and disconnected-sensor detection. They are not needed by the outlet sketch. The libraries expose asynchronous conversion and configurable resolution ([DallasTemperature](https://github.com/milesburton/Arduino-Temperature-Control-Library), [OneWire](https://github.com/PaulStoffregen/OneWire)).

The CLI alternative requires [Arduino CLI](https://arduino.github.io/arduino-cli/latest/installation/). Add the official ESP32 and ESP8266 package indexes and install their cores:

```powershell
arduino-cli config add board_manager.additional_urls "https://espressif.github.io/arduino-esp32/package_esp32_index.json"
arduino-cli config add board_manager.additional_urls "https://arduino.esp8266.com/stable/package_esp8266com_index.json"
arduino-cli core update-index
arduino-cli core install esp32:esp32
arduino-cli core install esp8266:esp8266
arduino-cli lib install OneWire DallasTemperature
arduino-cli board list
```

After creating/editing both private `secrets.h` files as described below, replace the COM port values with those shown by `arduino-cli board list`. Use these FQBNs only if board identification confirms the matching classic ESP32 Dev Module and NodeMCU 1.0 (ESP-12E):

```powershell
$esp32Port = "COM5"
$esp8266Port = "COM6"
arduino-cli compile --fqbn esp32:esp32:esp32 firmware\inlet_node
arduino-cli upload --fqbn esp32:esp32:esp32 --port $esp32Port firmware\inlet_node
arduino-cli compile --fqbn esp8266:esp8266:nodemcuv2 firmware\outlet_node
arduino-cli upload --fqbn esp8266:esp8266:nodemcuv2 --port $esp8266Port firmware\outlet_node
```

If actual MCU/board variants differ, run `arduino-cli board listall` and choose the verified FQBN instead of using these defaults.

```powershell
Copy-Item firmware\inlet_node\secrets.h.example firmware\inlet_node\secrets.h
Copy-Item firmware\outlet_node\secrets.h.example firmware\outlet_node\secrets.h
```

Edit both files with the same Wi-Fi name/password and laptop LAN address in `BACKEND_INGEST_URL`. The examples use public NTP hosts; replace `NTP_SERVER_1` and `NTP_SERVER_2` with a verified local time server if the network has no internet/NTP access. Keep the files private; Git ignores them.

The inlet example selects GPIO4 for `TEMP_SENSOR_PIN` as a conditional candidate. Confirm it on the exact ESP32 board before wiring. Verify the DS18B20 package lead order and whether the sensor assembly includes a pull-up; a bare 1-Wire sensor needs an appropriate data pull-up to the board's 3.3 V rail. Do not energize it based only on the example pin number.

In Arduino IDE, open `firmware/inlet_node/inlet_node.ino`, select the connected matching ESP32 (verify its physical model), select COM port, compile, upload. Then open `firmware/outlet_node/outlet_node.ino`, select **NodeMCU 1.0 (ESP-12E Module)** only if it matches your board, select COM port, compile, upload. Serial Monitor is 115200 baud. It prints HTTP status, raw ADC counts, pulse frequency, and clock status; counts are not engineering units until calibrated.

The ESP32 firmware requests DS18B20 temperature asynchronously at 9-bit resolution. It sends `null` until a first valid water-range sample arrives, then carries forward the last valid sample across transient conversion failures with age and sensor-connected metadata. The backend excludes stale/disconnected temperature from water-property calculations. The outlet payload remains temperature-null. Calibrated pressure/flow and the raw-frequency flow state can display before temperature is available; hydraulic localization and the residual detector require fresh temperature.

## Calibrate and configure

Finish [docs/WIRING.md](docs/WIRING.md) first.

1. Identify the pipe material, actual inner diameter, pressure-tap spacing, endpoint elevations, fittings and minor losses. Record sources and measurement uncertainty; do not substitute example values.
2. For each pressure sensor separately, record zero/gauge reference and several stable known pressure points across the operating range, pairing each reference Pa with raw ADC count. Stay inside verified electrical limits.
3. For each flow meter separately, collect timed-volume trials at multiple flow rates. Record pulse frequency and calculate `flow_m3_s = litres/(1000*seconds)`; repeat each point and quantify spread.
4. Build `nodes.inlet` and `nodes.outlet` pressure/flow point arrays from measured data. Out-of-calibration-span readings are rejected.
5. With verified temperature input, confirm plausible readings. Run repeated no-leak trials over the intended operating range; derive flow tolerance and combined `sigma_head_m` from measurement uncertainty and no-leak residuals.
6. Set the no-leak residual threshold and persistence only after evaluating no-leak false positives and known-leak trials. Test multiple known positions at least five times each; report error spread, false alarms and missed detections.

Start with `backend/calibration.example.json`; add measured `pressure_points` (`adc_raw`, `pressure_pa`) and `flow_points` (`hz`, `flow_m3_s`) for both nodes, measured system values including `minor_loss_m` and positive `sigma_head_m`, and trial-derived detection thresholds. Installation-specific `backend/calibration.json` is ignored by Git. Existing values in that file were not physically verified and remain unchanged by this implementation.

The same calibration document may include a `flow_state` object to tune the flow-pattern thresholds/confirmation counts. The API validates its ranges. Keep `idle_after_ms` at 5000 ms or greater; the state machine uses a strict `elapsed > idle_after_ms` check.

Post it while the backend is running:

```powershell
Invoke-RestMethod -Uri http://127.0.0.1:5000/api/calibration -Method Post -ContentType 'application/json' -InFile backend\calibration.json
```

The dashboard pipe form saves measured length, diameter, roughness, and elevation through `/api/config`. Set `minor_loss_m`, `sigma_head_m`, sensor points and detection thresholds in calibration JSON. Do not use unexplained nominal or zero values.

Calibration JSON validation/copy command:

```powershell
python -m backend.calibration path\to\measured-calibration.json --output backend\calibration.json
```

This validates schema and ranges, not physical correctness.

## End-to-end checks

1. Run `python -m unittest discover -s tests -v`.
2. Start backend and check health.
3. With sensors disconnected, verify the dashboard reports no live data, never normal.
4. After safe wiring/upload, check both nodes’ synchronized timestamps, age, and skew using `/api/latest`.
5. Calibrate and confirm live inputs stay within calibrated spans.
6. Collect no-leak and repeated known-position leak trials.
7. Report MAE, maximum error, spread, false-alarm and missed-detection rates before making accuracy claims.

## Physical items still unverified

- Pressure sensor models, voltage requirements/output ranges, connector pinouts, zero, and calibration.
- Flow models, supply, output topology/voltage, and pulse-to-flow relationship.
- DS18B20 package/module lead order, supply/pull-up arrangement, verified ESP32 temperature pin and live sensor response.
- NodeMCU revision and A0 full-scale voltage.
- Pump shutoff pressure and pressure ratings of wetted components.
- Pipe dimensions, elevation, leak-orifice details and minor losses.
- Empirical model validity, leak sensitivity and location accuracy.
