"""HTML for the operator console and the separate campus booking portal."""

import json
from html import escape

from .store import MAX_ATTENDANCE, MAX_NOTICE


def _value(value):
    if value is None:
        return ""
    if isinstance(value, (bool, list)):
        value = json.dumps(value, ensure_ascii=False)
    return escape(str(value), quote=True)


def _attrs(values):
    return " ".join(
        f'data-{key.replace("_", "-")}="{_value(value)}"' for key, value in values.items()
    )


def _page(title, body, *, console=False):
    script = '<script src="/static/console.js" defer></script>' if console else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>{_value(title)}</title><link rel="stylesheet" href="/static/console.css">
    {script}</head><body>{body}</body></html>"""


_BRAND_SYMBOL = '<span class="brand-symbol" aria-hidden="true"></span>'


def dashboard():
    phases = (("notice", "Notice"), ("inspect", "Inspect rooms"), ("book", "Reserve"), ("verify", "Verify receipt"))
    progress = "".join(f'<li id="phase-{key}" data-state="idle"><b>{label}</b>'
                       '<span class="phase-state">Waiting</span></li>' for key, label in phases)
    return _page("Relocation desk · Room Rescue", f"""
    <a class="skip" href="#main">Skip to operations</a>
    <header class="mast"><div class="frame mast-inner">
      <a class="brand" href="/about/" aria-label="Room Rescue home">{_BRAND_SYMBOL}Room Rescue</a>
      <span class="mast-label">Campus operations</span>
      <div class="mast-controls"><span class="connection" id="connection">Connecting</span>
        <div class="system-controls"><span id="system-status" class="pill" role="status">Connecting</span>
        <button id="operator-sign-in" type="button" class="sign-in-button" aria-haspopup="dialog" hidden>Operator sign in</button>
        <button id="stop" class="danger" type="button" disabled><i class="stop-icon" aria-hidden="true"></i><span id="stop-label">Stop agent</span></button>
        <button id="arm" class="secondary" type="button" hidden disabled>Re-arm agent</button></div>
      </div></div></header>
    <dialog id="sign-in-dialog" aria-labelledby="sign-in-title">
      <form id="sign-in-form" method="dialog">
        <h2 id="sign-in-title">Operator sign in</h2>
        <div class="sign-in-field-label"><label for="operator-link">Private operator link</label>
          <a href="/about/#operator-access">How to sign in</a></div>
        <input id="operator-link" type="password" required autocomplete="off" spellcheck="false" aria-describedby="sign-in-help" autofocus>
        <p class="input-help" id="sign-in-help">Paste the whole link for this desk, including <code>#operator=</code> and the key after it.
          On Windows, you can copy the URL from your operator shortcut’s Properties.</p>
        <p id="sign-in-error" role="alert"></p>
        <div class="sign-in-actions"><button type="button" class="outline" id="sign-in-cancel">Cancel</button>
          <button type="submit" class="primary" id="sign-in-submit">Sign in</button></div>
      </form>
    </dialog>
    <main id="main" class="frame">
      <div class="page-head"><div><h1>Relocation desk</h1>
        <nav class="desk-guide" aria-label="Room Rescue guide"><a href="/about/#how-it-works">How it works</a>
          <a href="/about/#faq">FAQs</a></nav></div>
        <div class="head-tools"><div class="model-foot"><span class="field-label">Inference</span><strong id="model-name">—</strong></div>
        <a class="notice-jump" href="#notice-heading">Publish a notice</a></div></div>
      <div id="feedback" role="status"></div>
      <div id="stop-evidence" hidden class="warning-box" role="status"></div>
      <div class="layout">
        <div class="primary-col">
          <section class="incident panel" aria-labelledby="incident-title">
            <div class="case-copy"><div class="incident-top"><p class="eyebrow"><span id="case-label">Case file</span><span id="incident-id"></span></p>
              <span id="incident-status" class="pill dark" aria-live="polite">Standby</span></div>
            <h2 id="incident-title">Awaiting a closure notice</h2>
            <p id="incident-reason" class="incident-reason">Publish a campus notice to start a browser run.</p>
            <div class="requirements" id="requirements"></div>
            <p class="case-usage" id="case-usage" hidden></p></div>
            <div class="case-image" aria-hidden="true"><img src="/static/campus-model.webp" alt="" width="960" height="640"></div>
          </section>
          <section class="phase-panel panel content-panel" aria-labelledby="phase-heading">
            <div class="section-head"><h2 id="phase-heading">Run progress</h2></div>
            <ol class="phase-list">{progress}</ol>
          </section>
          <section class="evidence-panel panel content-panel" aria-labelledby="evidence-heading">
            <div class="section-head"><h2 id="evidence-heading">Booking evidence</h2>
              <span class="small-caps" id="receipt-count">—</span></div>
            <div class="journey">
              <div><span>Original room</span><strong id="from-room">—</strong></div>
              <div class="journey-line" aria-hidden="true"></div>
              <div><span id="to-label">Replacement</span><strong id="to-room">Awaiting notice</strong></div>
            </div>
            <div class="evidence-grid"><div><span class="field-label">Saved receipt</span>
            <strong id="receipt-value">—</strong><small id="verification-label"></small></div><div><span class="field-label">Step-free route</span>
            <strong id="route-value">—</strong></div></div>
            <div id="room-evidence"></div>
            <details id="worker-preview" hidden><summary>Worker browser</summary>
              <figure><img id="worker-frame" alt="Latest read-only image of the worker's campus booking tab"></figure>
            </details>
          </section>
          <section class="audit-panel panel content-panel" aria-labelledby="audit-heading">
            <div class="section-head"><h2 id="audit-heading">Activity log</h2>
              <button type="button" class="link-btn" id="export" disabled>Save trace ↓</button></div>
            <ol id="audit-list" class="audit-list" tabindex="0" aria-labelledby="audit-heading"><li class="empty">Tool calls and decisions appear here during a run.</li></ol>
          </section>
        </div>
        <aside>
          <section class="notice-panel panel content-panel" aria-labelledby="notice-heading">
            <div class="section-head"><h2 id="notice-heading" tabindex="-1">Publish a notice</h2></div>
            <form id="notice-form">
              <label for="scenario">Sandbox scenario</label>
              <select id="scenario" name="scenario" aria-describedby="scenario-info">
                <option value="lift">Lift outage</option><option value="normal">Standard room closure</option>
                <option value="no_route">No verified route</option><option value="release">Voluntary release</option>
                <option value="contended">Room taken during booking</option>
                <option value="lost_ack">Lost booking confirmation</option>
                <option value="delayed">Delayed booking · test Stop</option>
              </select>
              <p class="input-help" id="scenario-info">The closest replacement depends on the affected lift.</p>
              <details><summary>Customize notice</summary>
                <label for="attendance">Attendees</label><input id="attendance" type="number" min="1" max="{MAX_ATTENDANCE}" step="1" value="30" required>
                <label for="notice-text">Notice text <span class="optional">(optional)</span></label>
                <textarea id="notice-text" rows="3" maxlength="{MAX_NOTICE}" placeholder="Use the scenario notice"></textarea>
              </details>
              <button id="publish" type="submit" class="primary" disabled>Publish closure notice <span aria-hidden="true">→</span></button>
            </form>
          </section>
          <section class="panel content-panel" aria-labelledby="history-heading">
            <div class="section-head"><h2 id="history-heading">Run history</h2></div>
            <ul class="history-list" id="history-list"><li class="empty">No incidents yet.</li></ul>
          </section>
        </aside>
      </div>
    </main>""", console=True)


def portal(detail):
    event_fields = {
        "id": detail["id"], "incident_id": detail["id"], "event_id": detail["event_id"],
        "name": detail["event"],
        **{key: detail.get(key) for key in (
            "room", "original_room", "original_room_name", "capacity_required", "equipment", "requires_step_free",
            "start", "end", "closure_verified", "failed_lift",
        )},
    }
    incident_id = _value(detail["id"])
    candidates = []
    for room in detail["rooms"]:
        name = _value(room["name"])
        available = room.get("available")
        candidates.append(f"""
        <tr data-room="{_value(room['id'])}" data-testid="room" {_attrs(room)}>
          <th scope="row">{name}<small>{_value(room["id"])}</small></th>
          <td>{_value(room["capacity"])}</td>
          <td>{_value(", ".join(room.get("equipment") or [])) or "—"}</td>
          <td>{_value(room.get("route")) or "Unknown"}<small>
            {"Verified" if room.get("route_verified") else "Unverified"}</small></td>
          <td>{"Available" if available else "Unavailable"}</td>
          <td><form method="post" action="/portal/{incident_id}/book">
            <input type="hidden" name="room_id" value="{_value(room['id'])}">
            <button class="outline" type="submit" aria-label="Book {name}">Book room</button>
          </form></td></tr>""")
    receipt = detail.get("receipt")
    confirmation = ""
    if receipt:
        confirmation = f"""<section id="receipt" data-testid="receipt" {_attrs(receipt)} class="receipt-card">
        <span class="eyebrow">SAVED RESERVATION</span><h2>{_value(receipt["room_name"])}</h2>
        <p>{_value(receipt["event_name"])} · Receipt {_value(receipt["id"])} · {_value(receipt["route"])}</p></section>"""
    return _page("Campus booking · Incident " + incident_id, f"""
    <header class="mast"><div class="frame mast-inner"><div class="brand">{_BRAND_SYMBOL}Campus booking</div>
      <span class="mast-label">Reservations</span><span class="portal-tag">Sandbox portal</span></div></header>
    <main class="frame portal-main">
      <div class="page-head"><div><p class="eyebrow">FACILITIES NOTICE · CASE {incident_id}</p>
      <h1>Room relocation</h1></div></div>
      <section class="panel content-panel"><h2>Closure notice</h2>
        <p id="notice" data-testid="incident">{_value(detail["notice"])}</p></section>
      <section id="event" data-testid="event" {_attrs(event_fields)} class="panel content-panel">
        <p class="eyebrow">EVENT RECORD</p><h2>{_value(detail["event"])}</h2>
        <p>Originally booked in {_value(detail["original_room_name"])} · {_value(detail["capacity_required"])} attendees ·
        {_value(", ".join(detail.get("equipment") or []))} ·
        {"Step-free access required" if detail.get("requires_step_free") else "Standard access"}</p>
        <p>{_value(detail["start"])} – {_value(detail["end"])}</p>
        <p>{"Facilities confirmed the room closure." if detail["closure_verified"] else "Facilities has no confirmed room closure."}
        {f'{_value(detail["failed_lift"])} is recorded out of service.' if detail["failed_lift"] else ""}</p></section>
      {confirmation}
      <section class="panel content-panel"><div class="section-head"><h2>Room availability</h2></div>
        <div class="table-scroll"><table><thead><tr><th>Room</th><th>Seats</th><th>Equipment</th>
        <th>Step-free route</th><th>Availability</th><th>Reservation</th></tr></thead>
        <tbody>{''.join(candidates)}</tbody></table></div></section>
    </main>""")
