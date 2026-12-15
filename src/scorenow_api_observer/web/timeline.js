"use strict";

const form = document.querySelector("#event-form");
const input = document.querySelector("#event-id");
const eventBrowser = document.querySelector("#event-browser");
const backToEvents = document.querySelector("#back-to-events");
const eventDate = document.querySelector("#event-date");
const eventLeague = document.querySelector("#event-league");
const eventListStatus = document.querySelector("#event-list-status");
const eventListWarning = document.querySelector("#event-list-warning");
const eventTable = document.querySelector("#event-table");
const eventList = document.querySelector("#event-list");
const searchStatus = document.querySelector("#search-status");
const warnings = document.querySelector("#search-warnings");
const results = document.querySelector("#results");
const count = document.querySelector("#snapshot-count");
const list = document.querySelector("#snapshot-list");
const previous = document.querySelector("#previous");
const next = document.querySelector("#next");
const detailStatus = document.querySelector("#detail-status");
const detailBody = document.querySelector("#detail-body");
const copyControls = document.querySelector("#snapshot-copy");
const copyButton = document.querySelector("#copy-snapshot");
const copyStatus = document.querySelector("#copy-status");
const manualCopy = document.querySelector("#manual-copy");
const manualCopyText = document.querySelector("#manual-copy-text");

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
const koreaClock = new Intl.DateTimeFormat("ko-KR", {
  timeZone: "Asia/Seoul",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

let eventListRequest;
let eventListing;
let lastGameButton;
let timelineRequest;
let snapshotRequest;
let eventPath;
let rows = [];
let rowButtons = [];
let selectedIndex = -1;
let visibleCopyPath;
let pendingCopyPath;
const copyStates = new Map();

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

function showLeagueOptions(leagues) {
  const selectedLeague = eventLeague.value;
  const nameCounts = new Map();
  for (const { name } of leagues) {
    nameCounts.set(name, (nameCounts.get(name) ?? 0) + 1);
  }
  eventLeague.replaceChildren(new Option("전체 리그", ""));
  for (const { id, name } of leagues) {
    const label = nameCounts.get(name) > 1 ? `${name} (${id})` : name;
    eventLeague.add(new Option(label, id));
  }
  eventLeague.value = leagues.some(({ id }) => id === selectedLeague) ? selectedLeague : "";
  eventLeague.disabled = leagues.length === 0;
}

function showEventList() {
  const leagueId = eventLeague.value;
  const { events, partial } = eventListing;
  const games = leagueId ? events.filter((game) => game.league_id === leagueId) : events;
  eventList.replaceChildren();
  for (const game of games) {
    const row = eventList.insertRow();
    const time = element("time", koreaClock.format(new Date(game.scheduled_at)));
    time.dateTime = game.scheduled_at;
    row.insertCell().append(time);
    row.insertCell().textContent = game.sport_name;
    row.insertCell().textContent = game.league_name;
    const button = element("button", game.home_name, "event-link");
    button.type = "button";
    button.setAttribute("aria-label", `${game.home_name} 대 ${game.away_name} 타임라인 보기`);
    row.insertCell().append(button);
    row.insertCell().textContent = game.away_name;
    row.addEventListener("click", () => openTimeline(game.event_id, button));
  }
  eventTable.hidden = games.length === 0;
  eventListStatus.hidden = games.length > 0;
  eventListStatus.textContent = eventDate.value
    ? "선택한 날짜에 저장된 경기가 없습니다."
    : "시작 예정일을 확인할 수 있는 경기가 없습니다.";
  eventListWarning.hidden = !partial;
  if (partial && !games.length) eventListStatus.textContent = "확인 가능한 경기가 없습니다.";
}

async function loadEventList() {
  eventListRequest?.abort();
  const request = new AbortController();
  eventListRequest = request;
  const query = eventDate.value ? `?date=${encodeURIComponent(eventDate.value)}` : "";
  eventLeague.disabled = true;
  eventTable.hidden = true;
  eventListWarning.hidden = true;
  eventListStatus.hidden = false;
  eventListStatus.textContent = "경기 목록을 불러오는 중입니다.";
  try {
    const listing = await getJSON(`/api/events${query}`, request.signal);
    if (request.signal.aborted) return;
    eventListing = listing;
    eventDate.value = listing.date ?? "";
    showLeagueOptions(listing.leagues);
    showEventList();
  } catch {
    if (!request.signal.aborted) {
      eventListing = undefined;
      eventListStatus.textContent = "경기 목록 조회 실패";
    }
  }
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

function hideCopyControls() {
  visibleCopyPath = undefined;
  copyControls.hidden = true;
  copyButton.onclick = null;
}

function updateCopyControls() {
  const state = copyStates.get(visibleCopyPath);
  copyButton.disabled = pendingCopyPath !== undefined;
  copyStatus.textContent = state?.message ?? "";
  manualCopy.hidden = state?.text === undefined;
  manualCopyText.value = state?.text ?? "";
}

async function loadCopyText(path) {
  const response = await fetch(path, { mode: "same-origin" }).catch(() => null);
  if (response?.ok) return response.text();
  const body = await response?.json().catch(() => null);
  throw new Error(body?.error ?? "타임라인 서버 응답을 확인해 주세요.");
}

async function writeClipboard(text) {
  if (!navigator.clipboard?.write || typeof ClipboardItem !== "function") return false;
  const blob = text.then((value) => new Blob([value], { type: "text/plain" }));
  // 쓰기가 먼저 거부되어도 뒤늦은 데이터 조회 실패를 처리합니다.
  blob.catch(() => {});
  try {
    await navigator.clipboard.write([new ClipboardItem({ "text/plain": blob })]);
    return true;
  } catch {
    return false;
  }
}

function showCopyControls({ event_id, snapshot_id }) {
  const path = `/api/events/${encodeURIComponent(event_id)}/snapshots/${encodeURIComponent(snapshot_id)}/copy-payload`;
  visibleCopyPath = path;
  copyButton.onclick = async () => {
    if (pendingCopyPath !== undefined) return;
    pendingCopyPath = path;
    copyStates.set(path, { message: "복사하는 중입니다." });
    updateCopyControls();
    const text = loadCopyText(path);
    const clipboardWritten = writeClipboard(text);
    try {
      const payload = await text;
      const copied = await clipboardWritten;
      const state = copied
        ? { message: "복사 완료" }
        : { message: "자동 복사에 실패했습니다. 아래 JSON을 선택해 복사해 주세요.", text: payload };
      copyStates.set(path, state);
    } catch (error) {
      copyStates.set(path, { message: `복사 데이터를 읽지 못했습니다. ${error.message}` });
    } finally {
      pendingCopyPath = undefined;
      updateCopyControls();
    }
  };
  updateCopyControls();
  copyControls.hidden = false;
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
  hideCopyControls();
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
    showCopyControls(snapshot);
    setDetailMessage("");
  } catch (error) {
    if (!request.signal.aborted) {
      setDetailMessage(`스냅샷을 읽지 못했습니다. ${error.message}`);
    }
  }
}

function clearTimeline() {
  timelineRequest?.abort();
  snapshotRequest?.abort();
  results.hidden = true;
  warnings.hidden = true;
  warnings.replaceChildren();
  list.replaceChildren();
  detailBody.replaceChildren();
  hideCopyControls();
  setDetailMessage("");
  searchStatus.textContent = "";
  rows = [];
  rowButtons = [];
  selectedIndex = -1;
}

async function openTimeline(eventId, gameButton) {
  clearTimeline();
  if (!eventId || eventId === "." || eventId === "..") {
    searchStatus.textContent = "올바른 경기 ID 하나를 입력해 주세요.";
    return;
  }
  if (!eventBrowser.hidden) {
    lastGameButton = gameButton;
    eventBrowser.hidden = true;
    backToEvents.hidden = false;
    backToEvents.focus();
  }
  input.value = eventId;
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
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  openTimeline(input.value.trim());
});

backToEvents.addEventListener("click", () => {
  clearTimeline();
  backToEvents.hidden = true;
  eventBrowser.hidden = false;
  (lastGameButton?.isConnected ? lastGameButton : eventDate).focus();
});

previous.addEventListener("click", () => selectSnapshot(selectedIndex - 1));
next.addEventListener("click", () => selectSnapshot(selectedIndex + 1));
manualCopyText.addEventListener("focus", () => manualCopyText.select());
eventDate.addEventListener("change", loadEventList);
eventLeague.addEventListener("change", showEventList);
loadEventList();
