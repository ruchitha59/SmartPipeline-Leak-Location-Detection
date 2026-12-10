/* Live hardware dashboard. There is no demo or simulated-data path. */
"use strict";

const API_CONFIG = { baseUrl: "", latestEndpoint: "/api/latest", historyEndpoint: "/api/history", configEndpoint: "/api/config", pollIntervalMs: 1500 };
const state = { latest: null, history: [], timer: null, lastSample: null, configuration: {}, seenEvents: new Set() };
const $ = (id) => document.getElementById(id);
const hasNumber = (value) => typeof value === "number" && Number.isFinite(value);
const fmt = (value, digits = 2) => hasNumber(value) ? value.toFixed(digits) : "—";
const nowText = () => new Date().toLocaleString();

function showToast(message) {
  const toast = $("toast"); toast.textContent = message; toast.classList.add("show");
  window.setTimeout(() => toast.classList.remove("show"), 2600);
}
function setDot(id, kind) { $(id).className = `dot ${kind === "good" ? "dot-good" : kind === "bad" ? "dot-bad" : "dot-warn"}`; }
function setText(id, value) { $(id).textContent = value; }
function flowText(value) { return hasNumber(value) ? `${fmt(value, 2)} <small>Hz</small>` : `— <small>Hz</small>`; }
function pressureText(value) { return hasNumber(value) ? `${fmt(value, 0)} <small>ADC</small>` : `— <small>ADC</small>`; }

function updateSensorCards(data) {
  $("p1Value").innerHTML = pressureText(data.raw_pressure_inlet);
  $("p2Value").innerHTML = pressureText(data.raw_pressure_outlet);
  $("q1Value").innerHTML = flowText(data.raw_flow_inlet_hz);
  $("q2Value").innerHTML = flowText(data.raw_flow_outlet_hz);
  const displayedTemperature = hasNumber(data.temperature_value_c) ? data.temperature_value_c : data.T;
  $("tempValue").innerHTML = hasNumber(displayedTemperature) ? `${fmt(displayedTemperature, 1)} <small>°C</small>` : `— <small>°C</small>`;
  const ns = data.node_status || {};
  [["p1State",data.raw_pressure_inlet,"inlet"],["p2State",data.raw_pressure_outlet,"outlet"],
   ["q1State",data.raw_flow_inlet_hz,"inlet"],["q2State",data.raw_flow_outlet_hz,"outlet"]]
    .forEach(([id,value,node]) => setText(id, hasNumber(value) ? (ns[node]?.connected === true ? "Live reading" : "Stale reading") : "Unavailable / uncalibrated"));
  const temperatureState = { LIVE: "Live reading", UNVERIFIED: "Reading · freshness unverified",
    STALE: "Stale reading", DISCONNECTED: "Sensor disconnected · last value retained", UNAVAILABLE: "Unavailable" };
  setText("tempState", temperatureState[data.temperature_status] || (hasNumber(displayedTemperature) ? "Reading · freshness unverified" : "Unavailable / uncalibrated"));
}
function updateConnectionStatus(data) {
  const ns = data.node_status || {};
  for (const [key, label] of [["inlet","ESP32 inlet"],["outlet","ESP8266 outlet"]]) {
    const node = ns[key] || {}, connected = node.connected === true;
    const age = hasNumber(node.age_ms) ? ` · ${Math.round(node.age_ms)} ms old` : "";
    setText(key === "inlet" ? "inletNodeStatus" : "outletNodeStatus", connected ? `Connected${age}` : "Disconnected / stale / no data");
    setDot(key === "inlet" ? "inletNodeDot" : "outletNodeDot", connected ? "good" : "bad");
  }
  const both = ns.inlet?.connected === true && ns.outlet?.connected === true;
  setDot("connectionDot", both ? "good" : "bad"); setDot("apiNodeDot", "good");
  setText("connectionText", both ? "Live sensor data" : "Waiting for both live nodes");
  setText("dataSourceStatus", "Live sensors via backend"); setText("modePill", "LIVE SENSOR MODE");
  $("demoToggle").textContent = "Reconnect";
}
function updatePipelineStatus(data) {
  const flowStatuses = { LEAK_DETECTED: "LEAK DETECTED", NORMAL_FLOW: "NORMAL FLOW",
    NO_WATER_FLOW: "NO WATER FLOW / IDLE", CALCULATING: "CALCULATING PIPELINE CONDITION...",
    SENSOR_DATA_UNAVAILABLE: "SENSOR / DATA UNAVAILABLE" };
  const status = flowStatuses[data.flow_state] || (data.leak_detected === true ? "LEAK DETECTED" : data.leak_detected === false ? "NORMAL" :
    data.leak_status === "SENSOR_DISCONNECTED" ? "SENSOR DISCONNECTED" :
    data.leak_status === "INVALID_SENSOR_DATA" ? "INVALID SENSOR DATA" :
    data.leak_status === "UNCALIBRATED" ? "CALIBRATION REQUIRED" :
    data.analysis_status === "estimated_unvalidated" ? "LEAK STATUS NOT CALIBRATED" : "WAITING FOR VALID DATA");
  setText("pipelineStatus", status);
  const normalState = status === "NORMAL" || status === "NORMAL FLOW";
  const symbol = $("statusSymbol"); symbol.className = `status-symbol ${normalState ? "good" : status === "LEAK DETECTED" || status.includes("DISCONNECTED") || status.includes("INVALID") ? "bad" : "neutral"}`;
  symbol.textContent = normalState ? "✓" : status.includes("LEAK") ? "!" : status.includes("DISCONNECTED") ? "!" : "…";
  const validLeak = data.leak_detected === true && hasNumber(data.x_est);
  if (validLeak) {
    const length = Number(state.configuration.pipe_length_m);
    const canPlaceMarker = Number.isFinite(length) && length > 0 && data.x_est >= 0 && data.x_est <= length;
    $("leakMarker").hidden = !canPlaceMarker;
    if (canPlaceMarker) $("leakMarker").style.left = `${data.x_est / length * 100}%`;
    setText("locationValue", `${fmt(data.x_est, data.detection_method === "flow_pattern_rule" ? 2 : 3)} m`);
    if (data.detection_method === "flow_pattern_rule") {
      const detectedAt = new Date(data.detection_timestamp_ms || data.timestamp_ms).toLocaleString();
      const placement = !Number.isFinite(length) || length <= 0 ? "Pipe length is not configured; marker position withheld" :
        !canPlaceMarker ? `Assigned location is beyond configured pipe length (${fmt(length, 2)} m); marker withheld` :
        data.location_clamped_to_pipe ? "Location assignment clamped to configured pipe length" : "Marker shown on configured pipe scale";
      setText("locationSub", `Rule-assigned location · ${placement} · detected ${detectedAt} · not hydraulic localization`);
    } else {
      setText("locationSub", canPlaceMarker ? "Estimated from inlet · experimental validation pending" : "Pipe length must contain this estimate before marker placement");
    }
  } else {
    $("leakMarker").hidden = true;
    setText("locationValue", "—");
    setText("locationSub", data.x_est != null ? "Estimate withheld until leak detection is calibrated" : "Available after calibration and validation");
  }
  if (hasNumber(data.Q_leak)) {
    setText("leakFlowLabel", data.leak_detected === true ? "Estimated leak flow (Q_leak)" : "Calibrated flow imbalance (Q1 − Q2)");
    setText("leakFlowValue", `${fmt(data.Q_leak * 60000, 3)} L/min`);
  } else if (hasNumber(data.flow_difference_hz)) {
    setText("leakFlowLabel", "Raw flow imbalance (Q1 − Q2)");
    setText("leakFlowValue", `${fmt(data.flow_difference_hz, 3)} Hz · uncalibrated frequency difference`);
  } else {
    setText("leakFlowLabel", "Leak flow / flow imbalance");
    setText("leakFlowValue", "Requires a fresh synchronized flow pair");
  }
  if (data.detection_method === "flow_pattern_rule" && hasNumber(data.flow_location_interval_lower) && hasNumber(data.flow_location_interval_upper)) {
    setText("uncertaintyLabel", "Flow-rule assignment interval");
    setText("uncertaintyValue", `${fmt(data.flow_location_interval_lower, 2)}–${fmt(data.flow_location_interval_upper, 2)} m · not statistical uncertainty`);
  } else if (hasNumber(data.uncertainty_lower) && hasNumber(data.uncertainty_upper)) {
    setText("uncertaintyLabel", "Hydraulic solver interval");
    setText("uncertaintyValue", `${fmt(data.uncertainty_lower, 3)}–${fmt(data.uncertainty_upper, 3)} m`);
  } else {
    setText("uncertaintyLabel", "Uncertainty interval");
    setText("uncertaintyValue", data.leak_detected === true ? "No validated interval available" : "—");
  }
  setText("residualValue", hasNumber(data.residual) ? fmt(data.residual, 5) : "—");
  setText("pipelineNote", data.analysis_reason || (data.analysis_status === "estimated_unvalidated" ? "Model output is unvalidated. Do not interpret as demonstrated location accuracy." :
    data.analysis_status === "uncalibrated_or_temperature_unavailable" ? "Live readings received; sensor calibration or verified temperature input is required." :
    data.leak_status === "SENSOR_DISCONNECTED" ? "No current synchronized data from both sensor nodes." : "Leak detection and location require calibrated sensors and hydraulic parameters."));
}
function updateHydraulicMetrics(data) {
  const h = data.hydraulic || {};
  const hydraulicReason = data.hydraulic_metrics_reason || data.analysis_reason || "Requires calibrated measurements and hydraulic parameters";
  setText("analysisLeakFlow", hasNumber(data.Q_leak) ? `${fmt(data.Q_leak * 60000, 3)} L/min` : "Requires inlet/outlet flow calibration (Hz → m³/s)");
  setText("analysisInletFlow", hasNumber(data.flow_frequency_inlet_hz) ? `${fmt(data.flow_frequency_inlet_hz, 3)} Hz` : "Requires a fresh synchronized pair");
  setText("analysisOutletFlow", hasNumber(data.flow_frequency_outlet_hz) ? `${fmt(data.flow_frequency_outlet_hz, 3)} Hz` : "Requires a fresh synchronized pair");
  setText("analysisFlowDifference", hasNumber(data.flow_difference_hz) ? `${fmt(data.flow_difference_hz, 3)} Hz` : "Requires a fresh synchronized pair");
  setText("analysisFlowRatio", hasNumber(data.flow_ratio) ? fmt(data.flow_ratio, 3) : data.flow_ratio_status || "Requires a fresh synchronized pair");
  setText("analysisFlowState", data.flow_evaluation || "Waiting for sensor data");
  setText("hydraulicDetectionState", data.hydraulic_leak_detected === true ? "Leak criteria met" :
    data.hydraulic_leak_detected === false ? "No hydraulic alert" : data.hydraulic_leak_status === "UNCALIBRATED" ? "Requires configured hydraulic detection thresholds" : hydraulicReason);
  const displayTemp = hasNumber(data.temperature_value_c) ? data.temperature_value_c : data.temperature_c;
  const tempSuffix = data.temperature_status === "STALE" ? " · STALE" : data.temperature_status === "DISCONNECTED" ? " · DISCONNECTED" : data.temperature_status === "UNVERIFIED" ? " · FRESHNESS UNVERIFIED" : "";
  setText("analysisTemperature", hasNumber(displayTemp) ? `${fmt(displayTemp, 1)} °C${tempSuffix}` : `Unavailable · ${data.temperature_status || "temperature not received"}`);
  setText("analysisRawPressureInlet", hasNumber(data.paired_raw_pressure_inlet_adc) ? `${fmt(data.paired_raw_pressure_inlet_adc, 0)} ADC` : "Requires a fresh synchronized pair");
  setText("analysisRawPressureOutlet", hasNumber(data.paired_raw_pressure_outlet_adc) ? `${fmt(data.paired_raw_pressure_outlet_adc, 0)} ADC` : "Requires a fresh synchronized pair");
  setText("analysisRawPressureDifference", hasNumber(data.raw_pressure_difference_adc) ? `${fmt(data.raw_pressure_difference_adc, 0)} ADC` : "Requires a fresh synchronized pair");
  setText("analysisPressureInlet", hasNumber(data.P1) ? `${fmt(data.P1, 0)} Pa` : "Requires inlet pressure calibration");
  setText("analysisPressureOutlet", hasNumber(data.P2) ? `${fmt(data.P2, 0)} Pa` : "Requires outlet pressure calibration");
  setText("reValue", hasNumber(h.reynolds_number) ? fmt(h.reynolds_number, 0) : "Requires calibrated flow, fresh temperature and pipe diameter");
  setText("velocityValue", hasNumber(h.velocity_m_s) ? `${fmt(h.velocity_m_s, 3)} m/s` : "Requires calibrated flow and pipe diameter");
  setText("frictionValue", hasNumber(h.friction_factor) ? fmt(h.friction_factor, 5) : "Requires calibrated flow, pipe geometry and water properties");
  setText("headValue", hasNumber(h.pressure_head_m) ? `${fmt(h.pressure_head_m, 3)} m` : hydraulicReason);
  const dp = hasNumber(h.pressure_difference_pa) ? h.pressure_difference_pa : data.pressure_difference_pa;
  setText("pressureDiffValue", hasNumber(dp) ? `${fmt(dp, 0)} Pa` : "Requires inlet/outlet pressure calibration");
  setText("confidenceValue", "Not experimentally validated");
}
function renderHistory() {
  const body = $("historyBody");
  if (!state.history.length) { body.innerHTML = '<tr><td colspan="6" class="empty-state">No experiment records yet.</td></tr>'; return; }
  body.innerHTML = [...state.history].slice(-12).reverse().map(row => `<tr><td>${new Date(row.timestamp_ms).toLocaleTimeString()}</td><td>${row.event_type ? row.event_type.replaceAll("_", " ") : row.leak_status || row.analysis_status || "—"}</td><td>${hasNumber(row.Q_leak) ? fmt(row.Q_leak * 60000, 3) : "—"}</td><td>${hasNumber(row.x_est) ? fmt(row.x_est, 3) : "—"}</td><td>${hasNumber(row.residual) ? fmt(row.residual, 5) : "—"}</td><td>${row.event_type ? "EVENT" : "LIVE"}</td></tr>`).join("");
}
function drawLineChart(canvasId, series, suffix = "") {
  const canvas = $(canvasId), ctx = canvas.getContext("2d"), rect = canvas.getBoundingClientRect(), dpr = window.devicePixelRatio || 1;
  canvas.width = Math.max(260, rect.width) * dpr; canvas.height = 150 * dpr; ctx.setTransform(dpr,0,0,dpr,0,0);
  const w = canvas.width / dpr, h = 150, pad = {l:32,r:8,t:10,b:22}; ctx.clearRect(0,0,w,h);
  const all = series.flatMap(s => s.values).filter(Number.isFinite);
  if (!all.length) { ctx.fillStyle="#8793a2";ctx.font="11px sans-serif";ctx.fillText("Waiting for live data",pad.l,75);return; }
  let min=Math.min(...all),max=Math.max(...all);if(min===max){min-=1;max+=1;}
  const count=Math.max(1,...series.map(s=>s.values.length));const x=i=>pad.l+i*(w-pad.l-pad.r)/Math.max(1,count-1),y=v=>pad.t+(max-v)*(h-pad.t-pad.b)/(max-min);
  ctx.strokeStyle="#edf1f5";ctx.lineWidth=1;for(let i=0;i<4;i++){const yy=pad.t+i*(h-pad.t-pad.b)/3;ctx.beginPath();ctx.moveTo(pad.l,yy);ctx.lineTo(w-pad.r,yy);ctx.stroke();}
  ctx.fillStyle="#8793a2";ctx.font="9px sans-serif";ctx.fillText(fmt(max,2)+suffix,2,14);ctx.fillText(fmt(min,2)+suffix,2,h-pad.b);
  series.forEach(s=>{ctx.strokeStyle=s.color;ctx.lineWidth=2;ctx.beginPath();s.values.forEach((v,i)=>{const xx=x(i),yy=y(v);if(i===0)ctx.moveTo(xx,yy);else ctx.lineTo(xx,yy);});ctx.stroke();});
}
function renderCharts(){
  drawLineChart("pressureChart",[{color:"#2878c7",values:state.history.map(r=>r.P1).filter(hasNumber).map(v=>v/1e6)},{color:"#1596a6",values:state.history.map(r=>r.P2).filter(hasNumber).map(v=>v/1e6)}]," MPa");
  drawLineChart("flowChart",[{color:"#2878c7",values:state.history.map(r=>r.Q1).filter(hasNumber).map(v=>v*60000)},{color:"#1596a6",values:state.history.map(r=>r.Q2).filter(hasNumber).map(v=>v*60000)}]," L/min");
  drawLineChart("temperatureChart",[{color:"#bd7a22",values:state.history.map(r=>r.T).filter(hasNumber)}]," °C");
}
function updateAll(data) {
  state.latest = data; updateConnectionStatus(data); updateSensorCards(data); updatePipelineStatus(data); updateHydraulicMetrics(data);
  for (const event of data.new_events || []) {
    const key = event.event_id || `${event.event_type}:${event.timestamp_ms}`;
    if (!state.seenEvents.has(key)) { state.seenEvents.add(key); state.history.push(event); }
  }
  if ((data.new_events || []).length) { renderHistory(); renderCharts(); }
  setText("lastUpdated", data.timestamp_ms ? new Date(data.timestamp_ms).toLocaleString() : "Waiting for synchronized timestamp");
  const key = data.timestamp_ms;
  if (key && key !== state.lastSample && (hasNumber(data.P1) || hasNumber(data.P2) || hasNumber(data.Q1) || hasNumber(data.Q2))) {
    state.lastSample = key; state.history.push(data); if(state.history.length>500)state.history.shift(); renderHistory(); renderCharts();
  }
}
async function requestJson(path, options = {}) {
  const controller = new AbortController(), timeout = setTimeout(() => controller.abort(), 3500);
  try { const response=await fetch(`${API_CONFIG.baseUrl}${path}`,{...options,signal:controller.signal,headers:{Accept:"application/json",...(options.headers||{})}}); if(!response.ok)throw new Error(`Backend HTTP ${response.status}`);return await response.json(); }
  finally { clearTimeout(timeout); }
}
async function refreshDashboard() {
  try { updateAll(await requestJson(API_CONFIG.latestEndpoint)); }
  catch (error) {
    setText("connectionText", "Backend disconnected / unavailable");setDot("connectionDot","bad");setDot("inletNodeDot","bad");setDot("outletNodeDot","bad");
    setText("inletNodeStatus","No backend connection");setText("outletNodeStatus","No backend connection");setText("pipelineStatus","BACKEND DISCONNECTED");
    $("statusSymbol").className="status-symbol bad";$("statusSymbol").textContent="!";$("leakMarker").hidden=true;
    setText("pipelineNote",`No current sensor data. ${error.name === "AbortError" ? "Backend request timed out." : error.message}`);
  }
}
async function loadConfiguration() {
  try {
    const cal=await requestJson("/api/calibration"),sys=cal.system||{};state.configuration=sys;
    if(hasNumber(sys.pipe_diameter_m))$("diameterInput").value=(sys.pipe_diameter_m*1000).toString();
    if(hasNumber(sys.pipe_length_m))$("lengthInput").value=sys.pipe_length_m.toString();
    if(hasNumber(sys.roughness_m))$("roughnessInput").value=sys.roughness_m.toString();
    if(hasNumber(sys.elevation_difference_m))$("elevationInput").value=sys.elevation_difference_m.toString();
    if(hasNumber(sys.pipe_length_m)){setText("pipeEndLabel",`${fmt(sys.pipe_length_m,2)} m`);setText("pipeScaleEnd",`${fmt(sys.pipe_length_m,2)} m`);}
  } catch (_) { setText("configMessage","Backend configuration unavailable."); }
}
async function updatePipelineConfiguration() {
  const diameterMm=Number($("diameterInput").value),length=Number($("lengthInput").value),roughnessRaw=$("roughnessInput").value.trim(),elevRaw=$("elevationInput").value.trim();
  if(!(diameterMm>0&&length>0&&roughnessRaw!==""&&elevRaw!==""&&Number(roughnessRaw)>=0&&Number.isFinite(Number(elevRaw)))){setText("configMessage","Enter measured diameter, length, roughness and elevation.");return false;}
  const config={pipe_diameter_m:diameterMm/1000,pipe_length_m:length,roughness_m:Number(roughnessRaw),elevation_difference_m:Number(elevRaw)};
  try { const result=await requestJson(API_CONFIG.configEndpoint,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(config)});state.configuration=result.system;setText("pipeEndLabel",`${fmt(length,2)} m`);setText("pipeScaleEnd",`${fmt(length,2)} m`);setText("configMessage","Measured pipe configuration saved to backend.");return true; }
  catch(error){setText("configMessage",`Could not save: ${error.message}`);return false;}
}
function downloadFile(filename,content,mime){const blob=new Blob([content],{type:mime}),url=URL.createObjectURL(blob),a=document.createElement("a");a.href=url;a.download=filename;a.click();URL.revokeObjectURL(url);}
async function exportData(format){try{const data=await requestJson("/api/history?limit=500"),rows=data.records||[];if(!rows.length){showToast("No experiment records available.");return;}if(format==="json")downloadFile("pipeline-experiment-history.json",JSON.stringify({configuration:state.configuration,records:rows},null,2),"application/json");else{const keys=["timestamp_ms","event_type","flow_state","leak_status","detection_method","flow_difference_hz","inlet_flow_hz","outlet_flow_hz","Q_leak","x_est","uncertainty_lower","uncertainty_upper","residual","P1","P2","Q1","Q2","T","analysis_status"];const csv=[keys.join(","),...rows.map(r=>keys.map(k=>JSON.stringify(r[k]??"")).join(","))].join("\n");downloadFile("pipeline-experiment-history.csv",csv,"text/csv");}showToast(`${format.toUpperCase()} export prepared from backend records.`);}catch(error){showToast(`Export failed: ${error.message}`);}}
async function loadHistory(){try{const data=await requestJson("/api/history?limit=500");state.history=data.records||[];for(const row of state.history){if(row.event_type)state.seenEvents.add(row.event_id||`${row.event_type}:${row.timestamp_ms}`);}renderHistory();renderCharts();}catch(_) { /* Backend may have no stored samples yet. */ }}
$("configForm").addEventListener("submit",async event=>{event.preventDefault();if(await updatePipelineConfiguration())showToast("Measured pipe configuration saved.");});
$("demoToggle").addEventListener("click",()=>{showToast("Checking live backend and sensor connections.");refreshDashboard();});
$("exportCsv").addEventListener("click",()=>exportData("csv"));$("exportJson").addEventListener("click",()=>exportData("json"));
window.addEventListener("resize",()=>{if(state.history.length)renderCharts();});
setText("lastUpdated","Waiting for live sensor data");setText("modePill","LIVE SENSOR MODE");loadConfiguration();loadHistory();refreshDashboard();state.timer=setInterval(refreshDashboard,API_CONFIG.pollIntervalMs);
