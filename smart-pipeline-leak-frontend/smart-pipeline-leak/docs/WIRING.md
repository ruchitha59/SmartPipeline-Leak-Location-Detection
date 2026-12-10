# Wiring and electrical verification

**Do not connect sensor VCC, GND, or signal wires until the exact sensor model/package and board revision are verified.** Pressure devices are only described as 0.5 MPa; flow output circuits, DS18B20 package/wiring, and NodeMCU version are not established. MCU pin assignments below are conditional destinations only.

## Architecture diagram

```mermaid
flowchart LR
  subgraph IN[Inlet]
    P1[Pressure sensor P1] --> C1[Verified pressure conditioner] --> A1[GPIO34 ADC]
    Q1[Flow sensor Q1] --> L1[Verified 3.3 V pulse interface] --> I1[GPIO27 input]
    T[DS18B20 temperature] -. GPIO4 candidate; verify pin and wiring .-> E32[ESP32 inlet board]
    A1 --> E32
    I1 --> E32
  end
  subgraph OUT[Outlet]
    P2[Pressure sensor P2] --> C2[Verified A0 conditioner] --> A0[NodeMCU A0]
    Q2[Flow sensor Q2] --> L2[Verified 3.3 V pulse interface] --> I2[NodeMCU D5 / GPIO14]
  end
  E32 -->|Wi-Fi HTTP POST| API[Flask API on laptop]
  I2 -->|Wi-Fi HTTP POST| API
  API --> MODEL[Calibration and hydraulic model]
  MODEL --> UI[Existing HTML/CSS dashboard]
  API --> LOG[JSONL logs]
```

## Pin-by-pin connections

| Board/pin | Intended connection | Current status and required verification |
|---|---|---|
| ESP32 GPIO34 / ADC1 | Inlet pressure ADC | GPIO34 is input-only. Conditional. Verify sensor output range and ESP32 ADC limit; size/test conditioning including tolerance and transients. Do not assume PRD SEN0257 divider values fit your sensor. |
| ESP32 GPIO27 | Inlet flow pulse | Conditional. Identify open-collector/open-drain vs push-pull and output high voltage. Ensure no signal above MCU 3.3 V logic limit. Choose pull-up/level interface only after identification. Firmware uses plain input. |
| ESP32 GPIO4 (candidate) | DS18B20 1-Wire data, selected by `TEMP_SENSOR_PIN` | Firmware support is present, but this pin is not physically verified on your board. Confirm board pinout and availability before use. |
| NodeMCU A0 | Outlet pressure ADC | **Do not wire until exact NodeMCU revision and A0 maximum are verified.** ESP8266 chip TOUT is 0–1.0 V. Some NodeMCU boards add a divider, but details vary. Inspect schematic and verify header limit, then design conditioning. |
| NodeMCU D5 / GPIO14 | Outlet flow pulse | Conditional. Identify output topology/voltage and ensure 3.3 V-safe logic. Firmware uses plain input without assumed pull-up. |
| Sensor VCC/GND | All five sensors | Unfinalized. Obtain each datasheet for voltage, current, polarity, signal reference, connector pinout, and isolation/ground requirements. Do not assume 5 V based on sensor type. |
| ESP32/NodeMCU USB | MCU power | Power boards separately with suitable USB supplies as board vendors specify. Never feed 5 V into a 3V3 pin. |
| Pump supply | Pump only | PRD calls for separate switched/fused pump power. Verify actual pump voltage/current and maximum pressure. Never power the pump from an MCU board. Keep mains wiring enclosed in certified adapters. |

The PRD’s ESP32 GPIO map assumes DevKitC hardware; verify the actual board. NodeMCU A0 may accept a different header range depending on its onboard divider. ESP8266 chip analog TOUT is lower-range than many development-board A0 headers; identify your revision.

## Component requirements (values TBD from datasheets)

Each pressure signal needs conditioning that scales the actual sensor’s full output plus fault/transient margin to the verified receiving ADC maximum. No divider resistor value is specified because the sensor signal and NodeMCU A0 range are unknown. Calculate with resistor tolerance, loading, ground offset, and protection requirements, then measure with a meter/scope before connecting to the MCU.

Flow output conditioning depends on circuit type. A 3.3 V pull-up is suitable only for a confirmed open-collector/open-drain output. A 5 V push-pull output needs a suitable level shifter. Do not connect an unknown signal directly to a GPIO.

The project request identifies the available temperature sensor as DS18B20. Inlet firmware requires the Arduino **OneWire** and **DallasTemperature** libraries. Confirm the package lead order and whether it is a bare device or module before wiring. A bare DS18B20 needs a pull-up on the 1-Wire data bus; verify the module does not already contain one and that supply/data are compatible with ESP32 3.3 V GPIO. Keep `TEMP_SENSOR_PIN` at the documented candidate only after verifying the exact board; do not wire based solely on this document.

## Pre-power checklist

1. Record exact sensor markings and obtain datasheets for each unit.
2. Record NodeMCU version and inspect its schematic for A0 attenuation and maximum voltage.
3. Confirm pressure sensor supply, signal min/max, connector pinout, pressure rating, and reference.
4. Confirm each flow sensor’s supply, pulse output type/voltage, pinout, and calibration method.
5. Confirm DS18B20 package/module pinout, supply arrangement, onboard pull-up, ESP32 GPIO4 availability and firmware libraries.
6. Design signal conditioning from those verified limits. With boards disconnected, use a current-limited supply and meter/scope to check signal range.
7. Connect each MCU signal only after its worst-case conditioned input is verified within that board’s limit.
8. Verify grounding or isolation needs. Keep wet parts and electronics separated; check for leaks before powering electronics.

Do not start wet-loop operation while voltage limits, pressure ratings, polarity, pinouts, or ground reference remain unknown.
