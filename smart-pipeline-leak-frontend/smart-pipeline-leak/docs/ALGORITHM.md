# Algorithm, objective function, and assumptions

## Hydraulic model

Inputs are paired endpoint pressures (Pa), flows (m³/s), temperature (°C), measured inner diameter `D`, pressure-tap spacing `L`, relative elevation `z1-z2`, roughness `epsilon`, and minor-loss head. Pure-water density and dynamic viscosity use the Kell and Vogel correlations over 0–100 °C. They approximate water at atmospheric pressure; unusual water quality and pressure are outside the model.

```text
A = pi*D^2/4
v = Q/A
Re = rho*v*D/mu
hf = f*(L/D)*(v^2/(2*g))
Htotal = P/(rho*g) + z + v^2/(2*g)
Q_leak = Q1 - Q2
```

Friction factor is `64/Re` for `Re <= 2300` and solved with bracketed Colebrook–White for `Re >= 4000`. The transitional range `2300 < Re < 4000` is rejected pending validation rather than assigned an arbitrary correlation.

The PRD’s total head includes elevation, but its location equation also adds elevation. The implementation counts it once by comparing measured pressure/velocity head (excluding elevation) with predicted losses (including elevation):

```text
DeltaH_measured = (P1-P2)/(rho*g) + (v1^2-v2^2)/(2*g)
DeltaH_predicted(x) = f1*(x/D)*(v1^2/(2*g))
                    + f2*((L-x)/D)*(v2^2/(2*g))
                    + h_minor + (z1-z2)
```

This is equivalent to total-head balance with elevation included on both sides consistently.

## PRD objective-function inconsistency

The PRD’s algorithm section gives `wP*eP² + wQ*eQ² + wB*eBalance²`; its later objective section gives only `wP*eP² + wQ*eQ²`. It does not define `eBalance`, measurement scales, or a candidate-dependent `Q2_predicted(x)`.

The implementation explicitly selects the available candidate-dependent pressure term:

```text
eH(x) = DeltaH_measured - DeltaH_predicted(x)
J(x) = [eH(x) / sigma_H]^2
```

`sigma_H` is a positive calibrated combined standard uncertainty in metres of head. The weight is `1/sigma_H²`, so `J` is dimensionless. The uncertainty must include pressure/flow measurement uncertainty and relevant geometry, elevation, friction, and minor-loss prediction uncertainty, derived by propagation or repeated calibration residuals. The backend refuses a location score without it.

The flow and balance terms are not silently ignored: `Q_leak=Q1-Q2` is separately logged and used for leak detection. `eQ` and `eBalance` do not enter localization because specified measurements provide no candidate-dependent prediction for them. Comparing `Q2` with `Q1-Q_leak` would be an identity; adding the measured flow mismatch as a constant cannot affect the argmin. A physical orifice term would require leak area, discharge coefficient, local pressure, and validation, which are not assumed.

## Detection rule

```text
Q_leak = Q1 - Q2
Qmean = (Q1 + Q2)/2
DeltaH_no_leak = full-length prediction using Q1=Q2=Qmean
e0_sigma = abs(DeltaH_measured - DeltaH_no_leak) / sigma_H
```

Alarm after `N` distinct synchronized sample pairs for which both `abs(Q_leak)` exceeds calibrated combined flow tolerance and `e0_sigma` exceeds `no_leak_residual_threshold_sigma`. Thresholds and persistence must be learned from no-leak and known-leak trials. This cannot distinguish a leak from sensor bias, transient flow, or unmodeled losses by itself.

## Bounded search and uncertainty

The solver searches `[0,L]` using a grid (default 1 mm, adjustable with `grid_step_m`). A boundary minimum, effectively flat objective, or interval spanning the full pipe is `unidentifiable`. It reports grid positions where `J(x) <= J_min+1`; this is a nominal one-parameter profile interval only for Gaussian errors, a locally adequate model, and correctly calibrated `sigma_H`. It is not an experimentally demonstrated accuracy band. The API sets confidence to null and labels solver output `estimated_unvalidated`.

## Calibration JSON fields

- `nodes.inlet/outlet.pressure_points`: `{ "adc_raw": number, "pressure_pa": number }`.
- `nodes.inlet/outlet.flow_points`: `{ "hz": number, "flow_m3_s": number }`.
- `system`: `pipe_length_m`, `pipe_diameter_m`, `roughness_m`, `minor_loss_m`, `elevation_difference_m`, `sigma_head_m`; optional `grid_step_m`.
- `detection`: `flow_imbalance_tolerance_m3_s`, `no_leak_residual_threshold_sigma`, `consecutive_windows`.

Sensor fits are linear and readings outside the calibration spans are rejected. Calibration utilities verify format, not truth of physical values.

## Assumptions and limitations

Steady, incompressible, single-phase water; fixed diameter; known tap geometry, elevation, roughness, minor loss; calibrated sensors; synchronized data; and valid friction regime are assumed. Endpoint-only sensing may not uniquely identify a leak. A 1 m demo does not imply performance on long pipelines. Validate ground truth across repeats and report MAE, maximum error, spread, false alarms and missed detections before claiming accuracy.
