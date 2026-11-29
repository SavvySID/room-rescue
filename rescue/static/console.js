"use strict";

const byId = (id) => document.getElementById(id);
let operator = sessionStorage.getItem("room-rescue-operator");
{
  const bootstrap = location.hash.match(/^#operator=([\w-]+)$/) || location.pathname.match(/^\/open\/([\w-]+)$/);
  if (bootstrap) {
    operator = bootstrap[1];
    history.replaceState(null, "", location.pathname === "/desk/" ? "/desk/" : "/");
    sessionStorage.setItem("room-rescue-operator", operator);
  }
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
let pollTimer;
let monitorResumeAt = 0;
let monitorStale = false;
let controlRevision = 0;
let authenticated = false;
let busy = false;
let historySignature = "";
let auditSignature = "";
let previewRequest = "";
let previewController = null;
let previewBlob = "";
let previewCase = null;
const signInMessage = "Sign in with your private operator link to publish notices and control the agent.";
const staleMessage = "Live updates interrupted. Displayed case details are from the last successful update.";

function element(tag, content, className) {
  const result = document.createElement(tag);
  if (content !== undefined) result.textContent = content;
  if (className) result.className = className;
  return result;
}

function setText(target, value) {
  if (target.textContent !== value) target.textContent = value;
}

function badge(target, status, dark = false) {
  let shade = "dark";
  if (status === "confirmed" || status === "running") shade = "good";
  if (status === "queued" || status === "needs_review") shade = "wait";
  if (status === "stopped" || status === "failed") shade = "alert";
  target.className = "pill " + (shade === "dark" && !dark ? "" : shade);
  setText(target, statusNames[status] || status);
}

function fetchFromDesk(path, key, options = {}) {
  return fetch(path, {
    signal: options.method === "POST" ? undefined : AbortSignal.timeout(6000),
    ...options, cache: "no-store", credentials: "omit", mode: "same-origin", redirect: "error",
    headers: {"X-Operator-Token": key, ...options.headers},
  });
}

async function request(path, options = {}) {
  if (!operator) throw new Error(signInMessage);
  const response = await fetchFromDesk(path, operator, options);
  if (response.status === 403) {
    signOut();
    throw new Error(signInMessage);
  }
  if (response.status === 429 && !options.method) {
    const error = new Error("Monitoring is temporarily rate-limited.");
    error.retryAfter = Math.max(1, Number(response.headers.get("Retry-After")) || 1);
    throw error;
  }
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
  const result = type?.startsWith("image/jpeg") ? await response.blob() :
    type?.includes("json") ? await response.json() : null;
  if (!operator) throw new Error(signInMessage);
  return result;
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
  const sig = JSON.stringify(items.map((item) => [item.id, item.status, item.event, item.scenario])) + ":" + currentId;
  if (sig === historySignature) return;
  historySignature = sig;
  const list = byId("history-list");
  const focusedId = list.contains(document.activeElement) ? document.activeElement.dataset.caseId : null;
  let restoreFocus;
  const nodes = items.map((item) => {
    const li = element("li");
    const button = element("button", undefined, "history-btn");
    button.type = "button";
    button.dataset.caseId = String(item.id);
    if (button.dataset.caseId === focusedId) restoreFocus = button;
    button.setAttribute("aria-current", String(item.id === currentId));
    const label = element("span", item.event || scenarioNames[item.scenario] || "Room relocation");
    label.prepend(element("small", "#" + item.id + " · "));
    const state = element("span");
    badge(state, item.status);
    button.append(label, state);
    button.onclick = async () => {
      selection = item.id;
      updatePreview();
      try { await refreshSelection(item.id); } catch (error) { if (operator) byId("feedback").textContent = error.message; }
    };
    li.append(button);
    return li;
  });
  list.replaceChildren(...(nodes.length ? nodes : [element("li", "No incidents yet.", "empty")]));
  restoreFocus?.focus({preventScroll: true});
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

function renderPhases(item) {
  const logs = item?.logs || [];
  const steps = new Set(logs.map((entry) => entry.step));
  const receipt = item?.receipt;
  const verified = Boolean(receipt && logs.some((entry) => entry.step === "verify" && entry.detail?.receipt === receipt.id));
  const held = item?.status === "needs_review" || item?.status === "stopped";
  const terminal = held || item?.status === "confirmed";
  function phase(name, done, underway, pending, complete, active) {
    let state = "idle", label = pending;
    if (done) { state = "done"; label = complete; }
    else if (underway) {
      state = terminal ? "held" : "current";
      label = terminal ? ({stopped: "Stopped", needs_review: "Needs review", confirmed: "Unverified"})[item.status] : active;
    }
    const node = byId("phase-" + name);
    node.dataset.state = state;
    setText(node.querySelector(".phase-state"), label);
  }
  phase("notice", steps.has("notice.received") || steps.has("notice"), item?.status === "awaiting_notice",
    "Waiting", "Received", "Awaiting bulletin");
  phase("inspect", steps.has("candidate"), steps.has("worker.claim"),
    "Waiting", "Rooms checked", steps.has("notice") ? "Checking" : "Assigned");
  phase("book", Boolean(receipt), steps.has("submit") || (held && steps.has("candidate")),
    "Waiting", "Saved", "Submitted");
  phase("verify", verified, Boolean(receipt),
    "Waiting", "Reopened", "Awaiting readback");
  const label = byId("verification-label");
  label.dataset.state = verified ? "done" : receipt ? (terminal ? "held" : "current") : "idle";
  setText(label, verified ? "Independently verified" : receipt ?
    (terminal ? "Saved · verification incomplete" : "Saved · verification pending") : "No saved reservation");
  return verified;
}

function renderCase(item) {
  latestCase = item;
  const verified = renderPhases(item);
  badge(byId("incident-status"), item?.status || "standby", true);
  const currentId = latestState?.active_incident ?? latestState?.incidents?.[0]?.id;
  setText(byId("case-label"), item && item.id !== currentId ? "Selected case" : "Case file");
  byId("incident-id").textContent = item ? " / " + String(item.id).padStart(3, "0") : "";
  byId("incident-title").textContent = item?.event || "Awaiting a closure notice";
  const lastStep = item?.logs?.at(-1);
  byId("incident-reason").textContent = verified && item.status === "confirmed" ?
    "Moved to " + item.receipt.room_name + ". " + item.receipt.route : item?.reason || (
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
  } else usageLine.textContent = "";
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
  if (!latestState || id !== displayedId) return;
  renderCase(detail);
  renderHistory(latestState?.incidents || [], id);
}

function updateControls() {
  const armed = latestState?.armed;
  const pending = Boolean(latestState?.stop_pending);
  const stopped = latestState?.operator_stopped;
  byId("publish").disabled = busy || !armed || monitorStale;
  byId("stop").disabled = !authenticated || (stopped && !pending && !monitorStale);
  byId("stop").hidden = !operator || (stopped && !pending && !monitorStale);
  byId("stop-label").textContent = pending ? "Retry Stop" : "Stop agent";
  byId("arm").hidden = !stopped || pending || Boolean(latestState?.dispatch_error);
  byId("arm").disabled = busy || byId("arm").hidden || monitorStale;
}

function showControlState(state) {
  latestState = state;
  let status = state.armed ? "Agent armed" : "Agent stopped";
  if (state.dispatch_error) status = "Dispatcher unavailable";
  if (state.stop_pending) status = "Stop pending";
  setText(byId("system-status"), status);
  byId("system-status").className = "pill " + (state.stop_pending ? "wait" : state.armed ? "good" : "alert");
  showStopEvidence(state);
  updateControls();
}

function showStopEvidence(state) {
  const panel = byId("stop-evidence");
  panel.hidden = state.armed;
  if (state.armed) return;
  if (state.stop_pending) {
    setText(panel, state.stop_error || "Dispatch paused. Waiting for Stop to persist and cleanup to finish.");
    return;
  }
  if (state.dispatch_error && !state.operator_stopped) {
    setText(panel, state.dispatch_error);
    return;
  }
  const stop = state.logs.findLast((entry) => entry.step === "operator.stop");
  const cleanup = stop && state.logs.findLast((entry) => entry.seq > stop.seq && entry.step === "operator.cleanup");
  if (cleanup?.detail.recovered_marker) {
    setText(panel, "Recovered Stop after restart. Original Stop timing and prior inference process exit are unverified.");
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
  setText(panel, parts.join(" · "));
}

function signOut() {
  operator = null;
  authenticated = false;
  clearInterval(pollTimer);
  sessionStorage.removeItem("room-rescue-operator");
  latestState = null;
  selection = null;
  renderCase(null);
  renderHistory([], null);
  updatePreview();
  updateControls();
  byId("stop-evidence").hidden = true;
  byId("stop-evidence").textContent = "";
  byId("receipt-count").textContent = "—";
  byId("model-name").textContent = "—";
  byId("verification-label").textContent = "Sign in to view";
  byId("connection").className = "connection";
  byId("connection").textContent = "Signed out";
  byId("system-status").className = "pill";
  setText(byId("system-status"), "Operator sign-in required");
  byId("system-status").hidden = true;
  byId("operator-sign-in").hidden = false;
  setText(byId("feedback"), signInMessage);
  finishDeskLaunch();
}

function keyFromPrivateLink(value) {
  let link;
  try { link = new URL(value); } catch { return null; }
  if (link.origin !== location.origin || link.username || link.password || link.search) return null;
  if (link.pathname === location.pathname) return link.hash.match(/^#operator=([\w-]{32,128})$/)?.[1];
  if (location.pathname === "/" && !link.hash) return link.pathname.match(/^\/open\/([\w-]{32,128})$/)?.[1];
  return null;
}

const signInDialog = byId("sign-in-dialog");
const signInField = byId("operator-link");
function finishDeskLaunch() {
  if (location.hash !== "#sign-in" || (operator && !authenticated)) return;
  history.replaceState(null, "", location.pathname + location.search);
  if (!operator && !signInDialog.open) {
    byId("operator-sign-in").focus();
    signInDialog.showModal();
  }
}
window.addEventListener("hashchange", finishDeskLaunch);
let signInCheck;
byId("operator-sign-in").onclick = () => signInDialog.showModal();
byId("sign-in-cancel").onclick = () => signInDialog.close();
signInDialog.addEventListener("close", () => {
  signInCheck?.abort();
  signInCheck = null;
  signInField.value = "";
  setText(byId("sign-in-error"), "");
  byId("sign-in-submit").disabled = false;
});
byId("sign-in-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (signInCheck) return;
  const key = keyFromPrivateLink(signInField.value.trim());
  signInField.value = "";
  const error = byId("sign-in-error");
  if (!key) {
    setText(error, "Paste the full private operator link for this desk.");
    signInField.focus();
    return;
  }
  const check = new AbortController();
  signInCheck = check;
  byId("sign-in-submit").disabled = true;
  setText(error, "");
  try {
    const response = await fetchFromDesk("/api/state", key, {
      method: "HEAD",
      signal: AbortSignal.any([check.signal, AbortSignal.timeout(6000)]),
    });
    if (response.status === 403) {
      setText(error, "This link was not accepted. Use the current private operator link.");
    } else if (response.status !== 204) {
      setText(error, "The desk is unavailable. Try again.");
    } else if (signInDialog.open && !check.signal.aborted) {
      sessionStorage.setItem("room-rescue-operator", key);
      location.reload();
      return;
    }
  } catch {
    if (!check.signal.aborted) setText(error, "Could not sign in. Try again.");
  } finally {
    if (signInCheck === check) {
      signInCheck = null;
      byId("sign-in-submit").disabled = false;
      signInField.focus();
    }
  }
});

async function updatePreview() {
  const preview = byId("worker-preview");
  const state = latestState;
  const id = selection ?? latestCase?.id;
  const visible = !monitorStale && Boolean(state?.preview_nonce && id === latestCase?.id && state.preview_incident === id);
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
    const frame = await request(next, {signal: controller.signal, headers: {"X-Preview-Nonce": state.preview_nonce}});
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
  if (!operator || polling || Date.now() < monitorResumeAt) return;
  polling = true;
  const revision = controlRevision;
  try {
    const state = await request("/api/state");
    if (revision !== controlRevision) return;
    authenticated = true;
    monitorStale = false;
    finishDeskLaunch();
    const records = state.incidents || [];
    if (selection !== null && !records.some((item) => item.id === selection)) selection = null;
    const id = selection ?? records[0]?.id;
    setText(byId("connection"), "Connected");
    byId("connection").className = "connection online";
    showControlState(state);
    byId("receipt-count").textContent = state.receipt_count == null ? "Receipt count unavailable" :
      state.receipt_count + (state.receipt_count === 1 ? " receipt" : " receipts") + " total";
    byId("model-name").textContent = {
      service: "Local · agent-owned", external: "Local · external server", none: "Rules baseline",
    }[state.model_owner] || state.model;
    renderHistory(records, id);
    await refreshSelection(id);
    updatePreview();
    if (byId("feedback").textContent === staleMessage) setText(byId("feedback"), "");
  } catch (error) {
    if (!operator || revision !== controlRevision) return;
    const paused = Boolean(error.retryAfter);
    monitorStale = true;
    monitorResumeAt = Date.now() + (error.retryAfter || 3) * 1000;
    if (!authenticated) {
      // A fresh operator tab must still be able to stop the agent if state reads fail.
      try {
        const auth = await fetchFromDesk("/api/state", operator, {method: "HEAD"});
        if (auth.status === 403) { signOut(); return; }
        authenticated = auth.status === 204;
      } catch { /* Keep controls locked until the desk confirms the key. */ }
    }
    setText(byId("connection"), paused ? "Monitoring paused" : "Connection lost");
    byId("connection").className = "connection offline";
    const knownStop = latestState?.stop_pending || latestState?.operator_stopped;
    const lastStatus = latestState?.stop_pending ? "Stop pending (last known)" : "Agent stopped (last known)";
    setText(byId("system-status"), knownStop ? lastStatus : "Status unknown");
    byId("system-status").className = "pill wait";
    byId("stop-evidence").hidden = !knownStop;
    if (latestCase) setText(byId("case-label"), "Last known case");
    if (!byId("feedback").textContent) setText(byId("feedback"), staleMessage);
    updatePreview();
    updateControls();
  } finally {
    polling = false;
  }
}

async function send(path, payload) {
  if (!authenticated || (path !== "/api/stop" && (busy || !latestState || monitorStale))) return;
  busy = true;
  updateControls();
  byId("feedback").textContent = "";
  try {
    const result = await request(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)});
    if (path === "/api/incidents") selection = null;
    else {
      controlRevision++;
      showControlState(result);
    }
    await poll();
  } catch (error) {
    if (operator) byId("feedback").textContent = error.message;
  } finally {
    busy = false;
    updateControls();
  }
}

byId("notice-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (byId("publish").disabled) return;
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
  pollTimer = setInterval(poll, 600);
} else {
  signOut();
}
