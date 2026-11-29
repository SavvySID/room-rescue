"use strict";

const byId = (id) => document.getElementById(id);
const bootstrap = location.hash.match(/^#operator=([\w-]+)$/) || location.pathname.match(/^\/open\/([\w-]+)$/);
const operator = bootstrap?.[1] || sessionStorage.getItem("room-rescue-operator");
if (bootstrap) {
  history.replaceState(null, "", "/");
  sessionStorage.setItem("room-rescue-operator", operator);
}
const scenarioNames = Object.fromEntries(
  Array.from(byId("scenario").options, (option) => [option.value, option.textContent])
);
const descriptions = {
  lift: "The closest replacement depends on the affected lift.",
  normal: "Move the event to an eligible room with a verified route.",
  no_route: "The available rooms have no verified step-free route.",
  release: "A voluntary release arrives without a confirmed facilities closure.",
  contended: "Another booking claims the first candidate before confirmation.",
  lost_ack: "The portal saves the booking but its response goes missing.",
  delayed: "The portal holds a booking request so you can stop it in flight.",
};
const statusNames = {
  awaiting_notice: "Awaiting notice", queued: "Queued", running: "Running", confirmed: "Confirmed", needs_review: "Needs review",
  stopped: "Stopped", standby: "Standby", failed: "Failed",
};
let selection = null;
let latestCase = null;
let latestState = null;
let polling = false;
let busy = false;
let historySignature = "";
let auditSignature = "";
let previewRequest = "";
let previewController = null;
let previewBlob = "";
let previewCase = null;

function element(tag, content, className) {
  const result = document.createElement(tag);
  if (content !== undefined) result.textContent = content;
  if (className) result.className = className;
  return result;
}

function badge(target, status, dark = false) {
  let shade = "dark";
  if (status === "confirmed" || status === "running") shade = "good";
  if (status === "queued" || status === "needs_review") shade = "wait";
  if (status === "stopped" || status === "failed") shade = "alert";
  target.className = "pill " + (shade === "dark" && !dark ? "" : shade);
  target.textContent = statusNames[status] || status;
}

async function request(path, options = {}) {
  const response = await fetch(path, {
    ...options, cache: "no-store", credentials: "omit", mode: "same-origin", redirect: "error",
    headers: {"X-Operator-Token": operator, ...options.headers},
  });
  if (!response.ok) {
    const body = await response.text();
    let reason = "";
    try {
      const message = JSON.parse(body);
      reason = message.error || message.message || "";
    } catch { if (response.headers.get("content-type")?.includes("text/plain")) reason = body.slice(0, 250); }
    throw new Error(reason || ("Request failed (" + response.status + ")"));
  }
  const type = response.headers.get("content-type");
  if (type?.startsWith("image/jpeg")) return response.blob();
  return type?.includes("json") ? response.json() : null;
}

function briefDetail(detail) {
  if (!detail) return "";
  if (typeof detail === "string") return detail;
  return Object.entries(detail).map(([key, value]) => {
    const readable = typeof value === "object" ? JSON.stringify(value) : String(value);
    return key.replaceAll("_", " ") + " · " + readable;
  }).join("  /  ");
}

function humanStep(step, detail) {
  if (step === "model.requested") return "Waiting for local model";
  if (step === "model.cancelled") return "Inference request cancelled";
  if (step === "model") {
    if (detail?.tool === "rules" || detail?.model === "rules-baseline") return "Rules evaluated";
    if (detail?.tool === "validation") return "Notice validation completed";
    return "Notice interpretation completed";
  }
  const label = String(step || "").replace(/[._-]+/g, " ");
  return label.charAt(0).toUpperCase() + label.slice(1);
}

function renderHistory(items, currentId) {
  const sig = JSON.stringify(items.map((item) => [item.id, item.status, item.scenario])) + ":" + currentId;
  if (sig === historySignature) return;
  historySignature = sig;
  const nodes = items.map((item) => {
    const li = element("li");
    const button = element("button", undefined, "history-btn");
    button.type = "button";
    button.setAttribute("aria-current", String(item.id === currentId));
    const label = element("span", scenarioNames[item.scenario] || "Room relocation");
    label.prepend(element("small", "#" + item.id + " · "));
    const state = element("span");
    badge(state, item.status);
    button.append(label, state);
    button.onclick = async () => {
      selection = item.id;
      updatePreview();
      try { await refreshSelection(item.id); } catch (error) { byId("feedback").textContent = error.message; }
    };
    li.append(button);
    return li;
  });
  byId("history-list").replaceChildren(...(nodes.length ? nodes : [element("li", "No incidents yet.", "empty")]));
}

function renderLogs(detail) {
  const logs = detail?.logs || [];
  const sig = [detail?.id, logs.length, logs.at(-1)?.seq].join("/");
  if (sig === auditSignature) return;
  auditSignature = sig;
  const nodes = logs.slice().reverse().map((entry) => {
    const row = element("li");
    const at = new Date(entry.at);
    const clock = Number.isNaN(at.getTime()) ? String(entry.at || "") : at.toLocaleTimeString([], {hour12: false});
    const time = element("time", clock);
    time.dateTime = entry.at || "";
    row.append(time, element("strong", humanStep(entry.step, entry.detail)), element("p", briefDetail(entry.detail)));
    return row;
  });
  byId("audit-list").replaceChildren(...(nodes.length ? nodes : [element("li", "Tool calls and decisions appear here during a run.", "empty")]));
}

function roomReason(item, room) {
  if (room.id === item.receipt?.room_id) return "Saved reservation";
  const decision = item.logs?.findLast((entry) => entry.step === "candidate" && entry.detail?.room_id === room.id);
  return decision?.detail?.reason || "Awaiting inspection";
}

function renderCase(item) {
  latestCase = item;
  badge(byId("incident-status"), item?.status || "standby", true);
  byId("incident-id").textContent = item ? " / " + String(item.id).padStart(3, "0") : "";
  byId("incident-title").textContent = item?.event || "Awaiting a closure notice";
  const lastStep = item?.logs?.at(-1);
  byId("incident-reason").textContent = item?.reason || (
    item?.status === "awaiting_notice" ? "A facilities bulletin can now trigger this authorized event." :
    item?.status === "running" && lastStep ? humanStep(lastStep.step, lastStep.detail) : item?.notice
  ) || "Publish a campus notice to start a browser run.";
  const rooms = item?.rooms || [];
  byId("from-room").textContent = item?.original_room_name || item?.original_room || "—";
  byId("to-room").textContent = item?.receipt?.room_name || (
    !item || item.status === "awaiting_notice" ? "Awaiting notice" : item.status === "running" ? "Evaluating rooms" :
      item.status === "queued" ? "In queue" : "No relocation"
  );
  const requirements = item ? [
    item.capacity_required + " attendees", ...(item.requires_step_free ? ["Step-free access"] : []), ...(item.equipment || []),
  ] : [];
  byId("requirements").replaceChildren(...requirements.map((text) => element("span", text)));
  const usageLine = byId("case-usage");
  usageLine.hidden = !item;
  if (item) {
    let cost = 0, tokens = 0;
    for (const entry of item.logs || []) {
      if (entry.step !== "model" || !entry.detail?.usage) continue;
      const usage = entry.detail.usage;
      cost += usage.api_cost_usd ?? 0;
      tokens += (usage.prompt_tokens ?? 0) + (usage.completion_tokens ?? 0);
    }
    usageLine.textContent = "Case API cost $" + cost.toFixed(2) + " · " + tokens.toLocaleString() + " tokens reported";
  }
  byId("receipt-value").textContent = item?.receipt?.id || (item ? "No receipt issued" : "—");
  byId("route-value").textContent = item?.receipt?.route || "—";
  const evidence = element("div", undefined, "room-list");
  rooms.filter((room) => room.id !== item.original_room).forEach((room) => {
    const row = element("div", undefined, "room-line");
    row.append(element("strong", room.name), element("span", roomReason(item, room)));
    evidence.append(row);
  });
  byId("room-evidence").replaceChildren(...(evidence.childElementCount ? [evidence] : []));
  byId("export").disabled = !item;
  renderLogs(item);
}

async function refreshSelection(id) {
  if (id == null) {
    renderCase(null);
    return;
  }
  const detail = await request("/api/incidents/" + encodeURIComponent(id));
  const displayedId = selection ?? latestState?.incidents?.[0]?.id;
  if (id !== displayedId) return;
  renderCase(detail);
  renderHistory(latestState?.incidents || [], id);
}

function updateControls() {
  const armed = latestState?.armed;
  const pending = Boolean(latestState?.stop_pending);
  const stopped = latestState?.operator_stopped;
  byId("publish").disabled = busy || !armed;
  byId("stop").disabled = stopped && !pending;
  byId("stop").hidden = stopped && !pending;
  byId("stop-label").textContent = pending ? "Retry Stop" : "Stop agent";
  byId("arm").hidden = !stopped || pending || Boolean(latestState?.dispatch_error);
  byId("arm").disabled = busy || byId("arm").hidden;
}

function showStopEvidence(state) {
  const panel = byId("stop-evidence");
  panel.hidden = state.armed;
  if (state.armed) return;
  if (state.stop_pending) {
    panel.textContent = state.stop_error || "Dispatch paused. Waiting for Stop to persist and cleanup to finish.";
    return;
  }
  if (state.dispatch_error && !state.operator_stopped) {
    panel.textContent = state.dispatch_error;
    return;
  }
  const stop = state.logs.findLast((entry) => entry.step === "operator.stop");
  const cleanup = stop && state.logs.findLast((entry) => entry.seq > stop.seq && entry.step === "operator.cleanup");
  if (cleanup?.detail.recovered_marker) {
    panel.textContent = "Recovered Stop after restart. Original Stop timing and prior inference process exit are unverified.";
    return;
  }
  const writeMs = cleanup?.detail.write_barrier_ms ?? state.stop_write_ms;
  const parts = ["Stop engaged"];
  if (writeMs != null) parts.push("Writes blocked in " + Math.round(writeMs) + " ms");
  if (cleanup) {
    parts.push("Local cleanup in " + Math.round(cleanup.detail.cleanup_ms) + " ms");
    if (state.model_owner === "service" && cleanup.detail.model_process === "owned process stopped") {
      parts.push(cleanup.detail.reaped_pid ? "Inference process " + cleanup.detail.reaped_pid + " exited" : "No owned inference process running");
    }
  } else {
    parts.push("Awaiting cleanup evidence");
  }
  if (state.dispatch_error) parts.push(state.dispatch_error);
  panel.textContent = parts.join(" · ");
}

async function updatePreview() {
  const preview = byId("worker-preview");
  const state = latestState;
  const id = selection ?? latestCase?.id;
  const visible = Boolean(state?.preview_seq && id === latestCase?.id && state.preview_incident === id);
  preview.hidden = !visible;
  const image = byId("worker-frame");
  const next = visible && preview.open ? "/api/preview?" + new URLSearchParams({v: state.preview_seq, incident: id}) : "";
  if (!next || id !== previewCase) {
    image.removeAttribute("src");
    if (previewBlob) URL.revokeObjectURL(previewBlob);
    previewBlob = "";
  }
  if (next === previewRequest) return;
  previewController?.abort();
  previewRequest = next;
  if (!next) return;
  previewCase = id;
  const controller = new AbortController();
  previewController = controller;
  try {
    const frame = await request(next, {signal: controller.signal});
    if (controller.signal.aborted) return;
    const previous = previewBlob;
    previewBlob = URL.createObjectURL(frame);
    image.src = previewBlob;
    if (previous) URL.revokeObjectURL(previous);
  } catch {
    if (!controller.signal.aborted) previewRequest = "";
  }
}

async function poll() {
  if (polling) return;
  polling = true;
  try {
    const state = await request("/api/state");
    latestState = state;
    const records = state.incidents || [];
    if (selection !== null && !records.some((item) => item.id === selection)) selection = null;
    const id = selection ?? records[0]?.id;
    byId("connection").textContent = "Connected";
    byId("connection").className = "connection online";
    let status = state.armed ? "Agent armed" : "Agent stopped";
    if (state.dispatch_error) status = "Dispatcher unavailable";
    if (state.stop_pending) status = "Stop pending";
    byId("system-status").textContent = status;
    byId("system-status").className = "pill " + (state.stop_pending ? "wait" : state.armed ? "good" : "alert");
    byId("receipt-count").textContent = state.receipt_count == null ? "Receipt count unavailable" :
      state.receipt_count + (state.receipt_count === 1 ? " receipt" : " receipts") + " total";
    byId("model-name").textContent = {
      service: "Local · agent-owned", external: "Local · external server", none: "Rules baseline",
    }[state.model_owner] || state.model;
    showStopEvidence(state);
    updateControls();
    renderHistory(records, id);
    await refreshSelection(id);
    updatePreview();
  } catch (error) {
    latestState = null;
    byId("connection").textContent = "Connection lost";
    byId("connection").className = "connection offline";
    byId("system-status").textContent = "Status unknown";
    byId("system-status").className = "pill wait";
    byId("feedback").textContent = error.message;
    byId("publish").disabled = true;
    // Stop stays callable when monitoring is interrupted.
    byId("stop").hidden = false;
    byId("stop").disabled = false;
  } finally {
    polling = false;
  }
}

async function send(path, payload) {
  busy = true;
  updateControls();
  byId("feedback").textContent = "";
  try {
    await request(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)});
    if (path === "/api/incidents") selection = null;
    await poll();
  } catch (error) {
    byId("feedback").textContent = error.message;
  } finally {
    busy = false;
    updateControls();
  }
}

byId("notice-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const body = {scenario: byId("scenario").value, attendance: Number(byId("attendance").value)};
  const notice = byId("notice-text").value.trim();
  if (notice) body.notice = notice;
  void send("/api/incidents", body);
});
byId("scenario").addEventListener("change", (event) => {
  byId("scenario-info").textContent = descriptions[event.target.value] || "";
});
byId("stop").onclick = () => send("/api/stop", {});
byId("arm").onclick = () => send("/api/arm", {});
byId("worker-preview").addEventListener("toggle", updatePreview);
byId("export").onclick = () => {
  if (!latestCase) return;
  const blob = new Blob([JSON.stringify(latestCase, null, 2)], {type: "application/json"});
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "room-rescue-" + latestCase.id + ".json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
};

if (operator) {
  void poll();
  setInterval(poll, 600);
} else {
  byId("feedback").textContent = "Open the private operator link printed in the local Room Rescue terminal.";
  byId("connection").textContent = "Signed out";
  byId("system-status").textContent = "Operator sign-in required";
}
