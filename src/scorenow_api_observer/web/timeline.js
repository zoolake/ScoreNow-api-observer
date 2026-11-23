"use strict";

const form = document.querySelector("#event-form");
const input = document.querySelector("#event-id");
const searchStatus = document.querySelector("#search-status");
const warnings = document.querySelector("#search-warnings");
const results = document.querySelector("#results");
const count = document.querySelector("#snapshot-count");
const list = document.querySelector("#snapshot-list");
const previous = document.querySelector("#previous");
const next = document.querySelector("#next");
const detailStatus = document.querySelector("#detail-status");
const detailBody = document.querySelector("#detail-body");

const koreaTime = new Intl.DateTimeFormat("ko-KR", {
  timeZone: "Asia/Seoul",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});

let timelineRequest;
let snapshotRequest;
let eventPath;
let rows = [];
let rowButtons = [];
let selectedIndex = -1;

function element(tag, label, className) {
  const node = document.createElement(tag);
  if (label !== undefined) node.textContent = label;
  if (className) node.className = className;
  return node;
}

function captureTime(value) {
  const time = element("time", `${koreaTime.format(new Date(value))} KST`);
  time.dateTime = value;
  return time;
}

async function getJSON(path, signal) {
  const response = await fetch(path, { signal });
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || "조회에 실패했습니다.");
  return body;
}

function statusLabel(row) {
  if (row.kind === "changed") return `변경 ${row.changes.length}개`;
  return {
    initial: "최초 상태",
    unchanged: "변경 없음",
    failed: "비교 실패",
  }[row.kind];
}

function showWarnings(timeline) {
  if (timeline.comparison_error) {
    warnings.append(element("p", `비교 실패 · ${timeline.comparison_error}`));
  }
  if (timeline.read_failures.length) {
    const details = element("details");
    const failures = element("ul");
    for (const failure of timeline.read_failures) {
      failures.append(element("li", `${failure.snapshot_id} · ${failure.message}`));
    }
    details.append(
      element("summary", `읽지 못한 스냅샷 ${timeline.read_failures.length}개`),
      failures,
    );
    warnings.append(details);
  }
  warnings.hidden = !warnings.childElementCount;
}

function showTimeline(timeline) {
  showWarnings(timeline);
  rows = timeline.rows;
  if (!rows.length) {
    searchStatus.textContent = timeline.read_failures.length
      ? "읽을 수 있는 스냅샷이 없습니다."
      : "이 경기의 저장 기록이 없습니다.";
    return;
  }
  count.textContent = `${rows.length}개`;
  rowButtons = rows.map((row, index) => {
    const item = element("li");
    const button = element("button", undefined, `snapshot-row ${row.kind}`);
    button.type = "button";
    button.setAttribute("aria-pressed", "false");
    button.dataset.snapshotId = row.snapshot_id;
    const summary = element("span", undefined, "snapshot-summary");
    summary.append(captureTime(row.captured_at), element("span", statusLabel(row), "tag"));
    button.append(summary, element("code", row.snapshot_id, "snapshot-id"));
    button.addEventListener("click", () => selectSnapshot(index));
    item.append(button);
    list.append(item);
    return button;
  });
  searchStatus.textContent = `${timeline.event_id} 경기`;
  results.hidden = false;
  selectSnapshot(0);
}

function showChanges(row) {
  const section = element("section", undefined, "changes");
  section.append(element("h3", statusLabel(row)));
  if (row.failures.length) {
    const failures = element("ul", undefined, "compare-failures");
    for (const failure of row.failures) failures.append(element("li", failure));
    section.append(failures);
  }
  if (!row.changes.length) return section;

  const wrapper = element("div", undefined, "change-table");
  const table = element("table");
  const head = table.createTHead().insertRow();
  for (const label of ["필드 경로", "이전", "이후"]) {
    const header = element("th", label);
    header.scope = "col";
    head.append(header);
  }
  const body = table.createTBody();
  for (const change of row.changes) {
    const values = body.insertRow();
    for (const value of [change.path, change.previous, change.current]) {
      values.insertCell().append(element("code", value));
    }
  }
  wrapper.append(table);
  section.append(wrapper);
  return section;
}

function setDetailMessage(message) {
  detailStatus.textContent = message;
  detailStatus.hidden = !message;
}

async function selectSnapshot(index) {
  if (index < 0 || index >= rows.length || selectedIndex === index) return;
  snapshotRequest?.abort();
  const request = new AbortController();
  snapshotRequest = request;

  rowButtons[selectedIndex]?.setAttribute("aria-pressed", "false");
  selectedIndex = index;
  const button = rowButtons[index];
  button.setAttribute("aria-pressed", "true");
  button.scrollIntoView({ block: "nearest" });
  previous.disabled = index === 0;
  next.disabled = index === rows.length - 1;
  const row = rows[index];
  setDetailMessage("스냅샷을 불러오는 중입니다.");
  detailBody.replaceChildren();

  try {
    const snapshot = await getJSON(
      `${eventPath}/snapshots/${encodeURIComponent(row.snapshot_id)}`,
      request.signal,
    );
    if (request.signal.aborted) return;
    const heading = element("p", undefined, "capture-metadata");
    heading.append(captureTime(snapshot.captured_at), element("code", snapshot.snapshot_id));
    const raw = element("section", undefined, "raw");
    const pre = element("pre", snapshot.event_json, "event-json");
    pre.tabIndex = 0;
    pre.setAttribute("aria-labelledby", "json-heading");
    const rawHeading = element("h3", "경기 JSON");
    rawHeading.id = "json-heading";
    raw.append(rawHeading, pre);
    detailBody.append(heading, showChanges(row), raw);
    setDetailMessage("");
  } catch (error) {
    if (!request.signal.aborted) {
      setDetailMessage(`스냅샷을 읽지 못했습니다. ${error.message}`);
    }
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  timelineRequest?.abort();
  snapshotRequest?.abort();
  results.hidden = true;
  warnings.hidden = true;
  warnings.replaceChildren();
  list.replaceChildren();
  detailBody.replaceChildren();
  selectedIndex = -1;

  const eventId = input.value.trim();
  if (!eventId || eventId === "." || eventId === "..") {
    searchStatus.textContent = "올바른 경기 ID 하나를 입력해 주세요.";
    return;
  }
  const request = new AbortController();
  timelineRequest = request;
  eventPath = `/api/events/${encodeURIComponent(eventId)}`;
  searchStatus.textContent = "타임라인을 불러오는 중입니다.";

  try {
    const timeline = await getJSON(`${eventPath}/timeline`, request.signal);
    if (!request.signal.aborted) showTimeline(timeline);
  } catch (error) {
    if (!request.signal.aborted) searchStatus.textContent = error.message;
  }
});

previous.addEventListener("click", () => selectSnapshot(selectedIndex - 1));
next.addEventListener("click", () => selectSnapshot(selectedIndex + 1));
