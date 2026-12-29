const $ = (id) => document.getElementById(id);
const levels = ["Off", "Light", "Medium", "High"];
const shortDate = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric" });
const editionDate = new Intl.DateTimeFormat("en-US", { dateStyle: "medium" });
const editionTime = new Intl.DateTimeFormat("en-US", { hour: "numeric", minute: "2-digit" });
const fullDate = new Intl.DateTimeFormat("en-US", { dateStyle: "medium", timeStyle: "short" });
let state, view = "today", busy = false, changing = false, undoId = "", message = "";
let connectionError = "";
let savedNote, savingNote = false;
let searchResults = [], searchParameters, hasMoreResults = false, searching = false;
let searchError = "", searchFiltersReady = false;
let connectionChanging = false;
let selectedStory;
let initialPreferences;
let preview = null, previewTimer = 0, previewTicket = 0, previewAbort = null;
const draftKey = "patchcue.note.draft";
const previewDelay = 300;
const assistants = { opencode: "OpenCode", codex: "Codex", claude: "Claude Code" };

async function api(route, data) {
  const options = data === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
  };
  const response = await fetch("/api/" + route, { ...options, signal: AbortSignal.timeout(28000) });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || "Couldn't connect to Dawnfold.");
  return payload;
}

function localDay() {
  const date = new Date();
  return [date.getFullYear(), date.getMonth() + 1, date.getDate()]
    .map((value) => String(value).padStart(2, "0")).join("-");
}

function updateExploreHint(level) {
  $("explore").setAttribute("aria-valuetext", levels[level]);
  $("explore-note").textContent = level === 0 ? "Keep discovery off. Followed topics and enabled assistant topics still apply."
    : level === 1 ? "Set aside one story on a nearby topic or a topic you don’t follow."
    : `Set aside up to ${level} stories across nearby and unfamiliar topics.`;
}

function renderPreview() {
  const box = $("explore-preview"), status = $("explore-preview-status"), list = $("explore-preview-list");
  box.hidden = !preview;
  box.classList.toggle("is-error", preview?.phase === "error");
  if (!preview) {
    status.textContent = "";
    list.replaceChildren();
    return;
  }
  const level = levels[preview.level] || String(preview.level);
  if (preview.phase === "loading") {
    status.textContent = `Previewing ${level} exploration…`;
    list.replaceChildren();
    return;
  }
  if (preview.phase === "error") {
    status.textContent = `Couldn’t preview ${level} exploration. ${preview.message}`;
    list.replaceChildren();
    return;
  }
  if (preview.day !== state.day) {
    box.classList.add("is-error");
    status.textContent = "This preview is for a different edition day. Move the slider to preview again.";
    list.replaceChildren();
    return;
  }
  const current = new Set((state.issue || []).map((item) => item.id));
  const additions = preview.issue.filter((item) => !current.has(item.id)).length;
  status.textContent = `Preview: ${level} exploration · ${preview.issue.length} proposed ${preview.issue.length === 1 ? "story" : "stories"}, ${additions ? `${additions} new` : "no new stories"} compared with your current edition.`;
  list.replaceChildren(...preview.issue.map((item, index) => {
    const isNew = !current.has(item.id);
    const row = document.createElement("li");
    row.className = "explore-preview-story"
      + (item.reason === "explore" ? " is-exploration" : "") + (isNew ? " is-new" : "");
    const number = document.createElement("span");
    number.className = "explore-preview-index";
    number.setAttribute("aria-hidden", "true");
    number.textContent = String(index + 1).padStart(2, "0");
    const body = document.createElement("div");
    const meta = document.createElement("span");
    meta.className = "explore-preview-meta";
    const topic = state.topics[item.topic] || item.topic || "Story";
    meta.textContent = item.reason === "explore" ? "Discover / " + topic : topic;
    body.append(meta);
    if (isNew) {
      const badge = document.createElement("span");
      badge.className = "explore-preview-new";
      badge.textContent = "New";
      body.append(" ", badge);
    }
    const title = document.createElement("span");
    title.className = "explore-preview-title";
    title.textContent = item.title;
    body.append(title);
    row.append(number, body);
    return row;
  }));
}

function resetPreview() {
  clearTimeout(previewTimer);
  previewTimer = 0;
  previewTicket += 1;
  previewAbort?.abort();
  previewAbort = null;
  preview = null;
  renderPreview();
}

function queuePreview(level) {
  clearTimeout(previewTimer);
  previewTicket += 1;
  previewAbort?.abort();
  previewAbort = null;
  preview = { level, phase: "loading" };
  renderPreview();
  const ticket = previewTicket;
  previewTimer = setTimeout(() => {
    previewTimer = 0;
    loadPreview(level, ticket);
  }, previewDelay);
}

async function loadPreview(level, ticket) {
  const controller = new AbortController();
  previewAbort = controller;
  const timeout = setTimeout(
    () => controller.abort(new DOMException("Preview timed out.", "TimeoutError")), 28000);
  try {
    const response = await fetch("/api/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ explore: level }),
      signal: controller.signal,
    });
    let payload = {};
    try {
      payload = await response.json();
    } catch (error) {
      if (error.name === "AbortError" || error.name === "TimeoutError") throw error;
    }
    if (!response.ok) throw new Error(payload.error || "Couldn't preview this exploration level.");
    if (!payload || typeof payload.day !== "string" || !Array.isArray(payload.issue) ||
        payload.issue.some((item) => !item || typeof item !== "object" ||
          typeof item.id !== "string" || typeof item.title !== "string")) {
      throw new Error("Dawnfold returned an unexpected preview.");
    }
    if (ticket !== previewTicket || !$("preferences").open) return;
    preview = { level, phase: "ready", day: payload.day, issue: payload.issue };
  } catch (error) {
    if (ticket !== previewTicket || !$("preferences").open) return;
    preview = { level, phase: "error", message: describeError(error) };
  } finally {
    clearTimeout(timeout);
    if (previewAbort === controller) previewAbort = null;
    if (ticket === previewTicket && $("preferences").open) renderPreview();
  }
}

function sourceName(key) {
  return state.sources[key]?.name || state.archivedSources?.[key] || key;
}

function makeStory(item, index) {
  const node = $("story-template").content.firstElementChild.cloneNode(true);
  const topic = state.topics[item.topic];
  const saved = state.saved.some((story) => story.id === item.id);
  node.dataset.id = item.id;
  node.classList.toggle("has-read", state.opened?.includes(item.id));
  node.classList.toggle("is-exploration", item.reason === "explore");
  node.querySelector(".story-index").textContent = String(index + 1).padStart(2, "0");
  node.querySelector(".topic").textContent = item.reason === "explore" ? "Discover / " + topic : topic;
  node.querySelector(".publisher").textContent = sourceName(item.source);
  const time = node.querySelector("time");
  const published = new Date(item.at * 1000);
  time.textContent = shortDate.format(published);
  time.dateTime = published.toISOString();
  time.title = fullDate.format(published);
  const title = node.querySelector(".story-title");
  title.href = item.url;
  title.textContent = item.title;
  const summary = node.querySelector(".summary");
  summary.textContent = item.summary;
  if (!item.summary) {
    summary.textContent = "No summary provided by the publisher.";
    summary.classList.add("missing-summary");
  }
  const reason = node.querySelector(".reason");
  reason.hidden = item.reason === "search";
  reason.textContent = ({
    explore: item.discovery === "adjacent"
      ? `Why this story · ${topic} is related to ${state.topics[item.via]}.`
      : `Why this story · Explore ${topic} beyond your followed topics.`,
    follow: item.project ? `Why this story · You follow ${topic}, a topic in your recent work on ${item.project}.`
      : `Why this story · You follow ${topic}.`,
    recurring: `Why this story · ${topic} has come up repeatedly in your conversations.`,
    keyword: `Why this story · Matches “${item.keyword}” in your interests.`,
    project: `Why this story · ${topic} is among your recent topics in ${item.project}.`,
    world: "Why this story · World coverage, independent of your interests.",
    edition: `Why this story · Recent coverage in ${topic}.`,
  })[item.reason] || "";
  const original = node.querySelector(".original");
  original.href = item.url;
  original.textContent = item.kind === "video" ? "Watch video ↗" : "Read original ↗";
  const bookmark = node.querySelector('[data-action="save"]');
  bookmark.textContent = saved ? "Saved" : "Save";
  bookmark.dataset.action = saved ? "unsave" : "save";
  bookmark.setAttribute("aria-pressed", String(saved));
  bookmark.disabled = busy || changing;
  const skip = node.querySelector('[data-action="hide"]');
  skip.hidden = view !== "today";
  skip.disabled = busy || changing;
  const options = node.querySelector('[data-action="options"]');
  options.disabled = busy || changing;
  options.title = "Story options";
  if (item.coverage.length) {
    const coverage = node.querySelector(".coverage");
    coverage.hidden = false;
    for (const other of item.coverage) {
      const row = document.createElement("li");
      const link = document.createElement("a");
      link.href = other.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = `${sourceName(other.source)} · ${other.title}`;
      row.append(link);
      coverage.querySelector("ul").append(row);
    }
  }
  return node;
}

function showState(title, note, action = "") {
  $("empty").hidden = false;
  $("empty-title").textContent = title;
  $("empty-note").textContent = note;
  $("empty-action").hidden = !action;
  $("empty-action").textContent = action;
}

function render() {
  const isSaved = view === "saved";
  const isSearch = view === "search";
  for (const tab of ["today", "saved", "search"]) {
    if (tab === view) $(tab + "-tab").setAttribute("aria-current", "page");
    else $(tab + "-tab").removeAttribute("aria-current");
  }
  $("main").setAttribute("aria-busy", String(busy));
  $("heading").textContent = isSearch ? "Article Archive" : isSaved ? "Saved Stories" : "Daily Edition";
  $("edition-meta").hidden = isSearch;
  $("archive-search").hidden = !isSearch;
  $("search-more").hidden = !isSearch || !hasMoreResults;
  $("search-more").disabled = searching;
  $("search-submit").disabled = searching || !state;
  $("search-tab").disabled = !state;
  $("search-status").textContent = searchError || (searching ? "Searching…"
    : isSearch && busy && !searchParameters ? "Preparing the article archive…"
    : searchParameters && !searchResults.length ? "No matching articles." : "");
  $("refresh").disabled = busy || changing || connectionChanging;
  $("refresh-label").textContent = busy ? "Fetching" : "Refresh";
  $("settings").disabled = !state || changing || busy || connectionChanging;
  const unavailable = state && view === "today" && !busy && state.issue.length
    && Object.values(state.health).every((source) => source.status === "error");
  const warning = message || (unavailable ? "Sources are offline. Showing the most recent cached stories." : "");
  $("notice").hidden = !warning;
  $("notice-text").textContent = warning;
  $("undo").hidden = !undoId;
  if (!state) {
    if (connectionError) showState("Dawnfold is offline", connectionError, "Try again");
    return;
  }

  const date = new Date(state.day + "T12:00:00");
  $("issue-date").dateTime = state.day;
  $("issue-date").textContent = editionDate.format(date);
  if (state.updated && state.checked === state.day) {
    const updated = new Date(state.updated * 1000);
    $("issue-time").dateTime = updated.toISOString();
    $("issue-time").textContent = editionTime.format(updated);
  } else {
    $("issue-time").removeAttribute("datetime");
    $("issue-time").textContent = "—";
  }
  $("saved-count").textContent = state.saved.length ? " " + state.saved.length : "";

  const stories = isSearch ? searchResults : isSaved ? state.saved : state.issue;
  const readCount = stories.filter((story) => state.opened?.includes(story.id)).length;
  const count = String(stories.length).padStart(2, "0");
  $("issue-count").textContent = isSearch ? count + " results shown"
    : busy && !stories.length && !isSaved ? "Fetching"
      : readCount ? `${readCount} of ${stories.length} read` : count + " total";
  const list = $("stories");
  const expanded = new Set([...list.querySelectorAll("details[open]")].map(node => node.closest(".story").dataset.id));
  const focused = list.contains(document.activeElement) ? document.activeElement : null;
  const focusId = focused?.closest(".story")?.dataset.id;
  const focusTarget = focused?.matches(".original, .story-title") ? "." + focused.className
    : focused?.matches("a") ? `a[href="${CSS.escape(focused.getAttribute("href"))}"]` : focused?.tagName;
  const nodes = stories.map(makeStory);
  for (const node of nodes) {
    if (expanded.has(node.dataset.id)) node.querySelector("details").open = true;
  }
  list.replaceChildren(...nodes);
  if (focusId && focusTarget) {
    const target = nodes.find(node => node.dataset.id === focusId);
    const element = focused.dataset.action
      ? target?.querySelector(`[data-action="${focused.dataset.action}"]`) : target?.querySelector(focusTarget);
    (element || $("heading")).focus({preventScroll:true});
  }
  $("empty").hidden = true;
  const health = Object.entries(state.health);
  const failures = health.filter(([, info]) => info.status === "error").length;
  if (!isSearch && !stories.length) {
    if (isSaved) showState("No saved stories", "Save something you’d like to read later.", "Back to today");
    else if (busy) showState("Preparing your edition", "Fetching stories from your enabled sources.");
    else if (connectionError) showState("Couldn't fetch stories", connectionError, "Try again");
    else if (!health.length) showState("No sources enabled", "Choose a few sources to start your edition.", "Reading settings");
    else if (failures === health.length) showState("Sources are unavailable", "Try again once your connection is back.", "Try again");
    else showState("No matching stories today", "Try following another topic, increasing exploration, or checking back later.", "Reading settings");
  }
  $("receipt-footer").hidden = isSaved || isSearch;
  $("export-edition").disabled = !stories.length || busy;
  $("skipped-stories").hidden = !state.skipped?.length;
  $("skipped-list").replaceChildren();
  for (const item of state.skipped || []) {
    const row = document.createElement("li");
    const label = document.createElement("div");
    label.textContent = item.title;
    const restore = document.createElement("button");
    restore.type = "button";
    restore.className = "outline";
    restore.textContent = "Restore";
    restore.addEventListener("click", () => action("undo", item.id));
    row.append(label, restore);
    $("skipped-list").append(row);
  }
  if (!savingNote && (savedNote === undefined || $("personal-note").value === savedNote)) {
    const initial = savedNote === undefined;
    savedNote = state.note || "";
    $("personal-note").value = savedNote;
    if (initial) {
      try {
        const draft = JSON.parse(sessionStorage.getItem(draftKey));
        if (draft && draft.text !== savedNote) {
          $("personal-note").value = draft.text;
          savedNote = draft.previous;
          $("note-status").textContent = "Draft restored";
        }
      } catch { /* Storage may be blocked in an embedded reader. */ }
    }
  }
  $("save-note").disabled = savingNote || $("personal-note").value === savedNote;
  $("health").hidden = !health.length;
  $("health-summary").textContent = failures
    ? `Sources · ${failures} unavailable`
    : `Sources · ${health.filter(([, info]) => info.status === "ok").length}/${health.length} updated`;
  const sourceRows = health.map(([key, info]) => {
    const li = document.createElement("li");
    const status = info.status === "ok" ? `${info.count} items fetched`
      : info.retryAt ? `Retry ${fullDate.format(info.retryAt * 1000)}${info.lastSuccess ? " · cached" : ""}`
      : info.lastSuccess ? "Unavailable · cached stories kept" : info.status === "pending" ? "Pending" : "Unavailable";
    li.textContent = `${sourceName(key)} · ${status}`;
    return li;
  });
  if (state.updated) {
    const li = document.createElement("li");
    li.textContent = "Last updated " + fullDate.format(new Date(state.updated * 1000));
    sourceRows.push(li);
  }
  $("health-list").replaceChildren(...sourceRows);
  if (preview && $("preferences").open) renderPreview();
}

function describeError(error) {
  return error.name === "TypeError" || error.name === "TimeoutError"
    ? "Check that Dawnfold is running on this device, then try again." : error.message;
}

function prepareSearchFilters() {
  if (searchFiltersReady) return;
  const topics = Object.entries(state.topics);
  const sources = Object.entries({
    ...state.archivedSources, ...Object.fromEntries(
      Object.entries(state.sources).map(([id, source]) => [id, source.name]),
    ),
  }).sort((a, b) => a[1].localeCompare(b[1]));
  for (const [id, label] of topics) $("search-topic").add(new Option(label, id));
  for (const [id, label] of sources) $("search-source").add(new Option(label, id));
  searchFiltersReady = true;
}

async function findArticles(more = false) {
  if (!state || searching) return;
  if (!more) {
    searchResults = [];
    hasMoreResults = false;
    searchParameters = {
      query: $("search-query").value.trim(),
      topic: $("search-topic").value,
      source: $("search-source").value,
      days: Number($("search-days").value),
    };
  }
  searching = true;
  searchError = "";
  render();
  const offset = searchResults.length;
  let addedResults = false;
  try {
    const page = await api("search", { ...searchParameters, offset });
    searchResults = [...searchResults, ...page.results];
    addedResults = page.results.length > 0;
    hasMoreResults = page.hasMore;
  } catch (error) {
    searchError = describeError(error);
  } finally {
    searching = false;
    render();
    if (view === "search" && more && addedResults) {
      $("stories").children[offset]?.querySelector(".story-title")?.focus();
    }
  }
}

async function load(force = false, read = false) {
  if (busy || changing || connectionChanging) return;
  busy = true;
  connectionError = "";
  render();
  try {
    if (read || !state) state = await api("issue");
    if (force || state.refreshing) {
      render();
      state = await api("refresh", { force });
    }
    if (force) {
      const sources = Object.values(state.health);
      message = sources.some((source) => source.status === "ok") ? "Edition refreshed."
        : sources.length ? "Sources are unavailable. Any recent cached stories are still readable." : "";
    }
  } catch (error) {
    connectionError = describeError(error);
    message = connectionError;
  } finally {
    busy = false;
    render();
    if (view === "search" && !searchParameters) findArticles();
  }
}

function checkbox(container, key, label, checked, style) {
  const row = document.createElement("label");
  const box = document.createElement("input");
  box.type = "checkbox";
  box.value = key;
  box.checked = checked;
  const name = document.createElement("span");
  name.textContent = label;
  row.append(box, name);
  container.append(row);
  if (style) row.className = style;
}

function connectionRow(container, title, detail, operation, ident, action) {
  const row = document.createElement("li");
  const description = document.createElement("div");
  const heading = document.createElement("strong");
  heading.textContent = title;
  const body = document.createElement("span");
  body.textContent = detail;
  description.append(heading, body);
  const button = document.createElement("button");
  button.type = "button";
  button.className = "outline";
  button.textContent = action;
  button.setAttribute("aria-label", `${action}: ${title}`);
  button.disabled = connectionChanging;
  button.addEventListener("click", () => changeConnection({operation, id: ident}));
  row.append(description, button);
  container.append(row);
}

function renderConnections() {
  const connections = state.connections || [];
  $("assistant-list").replaceChildren();
  $("project-list").replaceChildren();
  const unavailable = !state.activity;
  $("connect-assistant").disabled = unavailable || connectionChanging;
  $("sync-assistants").disabled = unavailable || connectionChanging || !connections.length;
  if (!connectionChanging) $("personalize-activity").checked = state.activityPersonalize;
  $("personalize-activity").disabled = unavailable || connectionChanging;
  if (unavailable) {
    $("assistant-status").hidden = false;
    $("assistant-status").textContent = "Restart the local Dawnfold service to connect assistants.";
    return;
  }
  for (const item of connections) {
    const report = state.connectionHealth[item.id];
    const status = report?.status === "ready" ? "Checked " + fullDate.format(report.checked * 1000)
      : report?.status === "empty" ? (item.host === "codex"
        ? "No recent messages in this folder for the current Codex account"
        : "No recent messages found in this folder")
      : report?.status === "unavailable" ? "Unavailable · previous signals kept" : "Waiting to sync";
    connectionRow($("assistant-list"), `${assistants[item.host]} · ${item.label}`,
      `${status} · ${item.root}`, "remove", item.id, "Disconnect");
  }
  const recurring = state.activity.recurring.map((topic) => state.topics[topic]);
  $("recurring-interests").hidden = !recurring.length;
  $("recurring-interests").textContent = "Recurring topics · " + recurring.join(", ");
  for (const project of state.activity.projects) {
    const status = ({ waiting: "No recent sessions", inactive: "Earlier activity", recent: "Recent activity",
      review: "Completion mentioned · review", completed: "Completed" })[project.status];
    const activityDate = project.completionAt || project.lastActivity;
    const detail = [status, activityDate ? shortDate.format(activityDate * 1000) : "",
      project.newActivity ? "New activity after completion" : "",
      ...project.directions].filter(Boolean).join(" · ");
    const complete = project.status === "completed";
    connectionRow($("project-list"), project.label, detail, complete || project.status === "review" ? "reopen" : "complete",
      project.id, complete ? "Reopen" : project.status === "review" ? "Still active" : "Mark complete");
    if (project.status === "review") {
      const confirm = document.createElement("button");
      confirm.type = "button";
      confirm.className = "outline";
      confirm.textContent = "Confirm complete";
      confirm.disabled = connectionChanging;
      confirm.setAttribute("aria-label", `Confirm complete: ${project.label}`);
      confirm.addEventListener("click", () => changeConnection({operation:"complete", id:project.id}));
      $("project-list").lastElementChild.append(confirm);
    }
  }
}

async function changeConnection(payload) {
  if (connectionChanging || changing || !state) return;
  connectionChanging = true;
  $("apply-settings").disabled = true;
  const status = $("assistant-status");
  status.hidden = false;
  status.textContent = "Updating…";
  renderConnections();
  try {
    state = await api("connections", payload);
    status.textContent = ({add:"Folder connected. Sync started.", remove:"Folder disconnected and its signals cleared.",
      sync:"Sync requested.", complete:"Project marked complete.", reopen:"Project marked open.",
      personalize:"Edition preference saved."})[payload.operation];
    if (payload.operation === "add") {
      $("assistant-folder").value = "";
      $("assistant-label").value = "";
    }
    if (payload.operation === "add" || payload.operation === "sync") {
      const previous = Math.max(0, ...Object.values(state.connectionHealth).map((item) => item.checked));
      for (let attempt = 0; attempt < 12 && $("preferences").open; attempt++) {
        await new Promise((resolve) => setTimeout(resolve, 1000));
        const next = await api("issue");
        state = next;
        renderConnections();
        if (Object.values(next.connectionHealth).some((item) => item.checked > previous)) break;
      }
    }
  } catch (error) {
    status.textContent = describeError(error);
  } finally {
    connectionChanging = false;
    $("apply-settings").disabled = false;
    renderConnections();
    render();
  }
}

function openSettings() {
  if (!state || changing || busy) return;
  resetPreview();
  initialPreferences = state.prefs;
  for (const key of ["topics", "muted", "sources", "suggestions"]) $(key).replaceChildren();
  for (const [key, title] of Object.entries(state.topics)) {
    checkbox($("topics"), key, title, state.prefs.topics.includes(key));
    checkbox($("muted"), key, title, state.prefs.muted.includes(key));
  }
  for (const [key, source] of Object.entries(state.sources)) {
    checkbox($("sources"), key, source.name + (source.kind === "video" ? " · YouTube" : ""),
      state.prefs.sources.includes(key));
  }
  $("explore").value = state.prefs.explore;
  $("keywords").value = (state.prefs.keywords || []).join("\n");
  const reduced = $("reduced-topics");
  reduced.replaceChildren();
  reduced.hidden = !Object.keys(state.less || {}).length;
  for (const key of Object.keys(state.less || {})) {
    const reset = document.createElement("button");
    reset.type = "button";
    reset.className = "outline";
    reset.textContent = `Restore ${state.topics[key]} · reduced until ${shortDate.format(state.less[key] * 1000)}`;
    reset.addEventListener("click", async () => {
      await feedback(key, "reset");
      if (!state.less[key]) reset.remove();
    });
    reduced.append(reset);
  }
  updateExploreHint(state.prefs.explore);
  $("settings-error").hidden = true;
  $("suggestion-note").hidden = true;
  $("assistant-status").hidden = true;
  renderConnections();
  $("preferences").showModal();
  if ($("backup-settings").open) loadBackups();
}

async function loadBackups(create = false) {
  const status = $("backup-status");
  const button = $("backup-now");
  if (button.disabled) return;
  button.disabled = true;
  status.textContent = create ? "Saving a local copy…" : "Checking backups…";
  try {
    if (create) await api("backups", {});
    const {backups} = await api("backups");
    const list = $("backup-list");
    list.replaceChildren();
    for (const item of backups) {
      const row = document.createElement("li");
      const label = document.createElement("div");
      const date = item.name.match(/(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})/);
      const stamp = date ? new Date(+date[1], date[2] - 1, +date[3], +date[4], +date[5], +date[6]) : null;
      label.textContent = `${stamp ? fullDate.format(stamp) : item.name} · ${Math.ceil(item.size / 1024)} KB`;
      const restore = document.createElement("button");
      restore.type = "button";
      restore.className = "outline";
      restore.textContent = "Restore";
      restore.setAttribute("aria-label", "Restore " + label.textContent);
      restore.addEventListener("click", () => {
        $("restore-name").textContent = label.textContent;
        $("confirm-restore").dataset.name = item.name;
        $("restore-error").hidden = true;
        $("restore-dialog").showModal();
      });
      row.append(label, restore);
      list.append(row);
    }
    status.textContent = create ? "Backup saved on this device." : backups.length ? "" : "No backups yet.";
  } catch (error) {
    status.textContent = describeError(error);
  } finally {
    button.disabled = false;
  }
}

$("backup-settings").addEventListener("toggle", () => {
  if ($("backup-settings").open) loadBackups();
});
$("backup-now").addEventListener("click", () => loadBackups(true));
$("cancel-restore").addEventListener("click", () => $("restore-dialog").close());
$("confirm-restore").addEventListener("click", async () => {
  const button = $("confirm-restore");
  if (changing || busy || savingNote || connectionChanging) return;
  if ($("personal-note").value !== savedNote) {
    $("restore-error").textContent = "Save your draft before restoring.";
    $("restore-error").hidden = false;
    return;
  }
  changing = true;
  button.disabled = true;
  try {
    state = await api("restore", {name:button.dataset.name});
    $("restore-dialog").close();
    $("preferences").close();
    view = "today";
    searchResults = [];
    searchParameters = undefined;
    undoId = "";
    message = "Backup restored. A copy of your previous data is available in Settings.";
    window.scrollTo(0, 0);
  } catch (error) {
    $("restore-error").textContent = describeError(error);
    $("restore-error").hidden = false;
  } finally {
    changing = false;
    button.disabled = false;
    render();
  }
});

async function savePreferences(prefs) {
  changing = true;
  $("apply-settings").disabled = true;
  $("explore").disabled = true;
  try {
    state = await api("preferences", {...prefs, previous: initialPreferences});
    return true;
  } catch (error) {
    const explanation = describeError(error);
    if ($("preferences").open) {
      $("settings-error").textContent = explanation;
      $("settings-error").hidden = false;
    } else message = explanation;
    return false;
  } finally {
    changing = false;
    $("apply-settings").disabled = false;
    $("explore").disabled = false;
    render();
  }
}

function clearChat() {
  $("chat-file").value = "";
  $("chat-text").value = "";
}

async function action(name, id) {
  if (changing || busy || connectionChanging) return;
  changing = true;
  try {
    state = await api("action", { action: name, id });
    if ($("story-options").open) $("story-options").close();
    if (name === "hide") undoId = id;
    if (name === "undo" && id === undoId) undoId = "";
    message = ({ save: "Story saved.", unsave: "Story removed from Saved.", hide: "Story skipped.",
      undo: "Story restored.", read: "Marked as read.", unread: "Marked as unread." })[name];
  } catch (error) {
    message = describeError(error);
    if ($("story-options").open) {
      $("options-error").textContent = message;
      $("options-error").hidden = false;
    }
  } finally {
    changing = false;
    render();
    if (name === "hide" && undoId) $("undo").focus();
    if (name === "save" || name === "unsave") {
      const target = document.querySelector(`[data-id="${id}"] [aria-pressed]`);
      (target || $("heading")).focus({ preventScroll: true });
    }
    if (name === "undo") (document.querySelector(`[data-id="${id}"] .story-title`) || $("heading")).focus();
  }
}

async function feedback(topic, action) {
  if (changing || busy || connectionChanging) return;
  changing = true;
  try {
    state = await api("feedback", {topic, action});
    if ($("story-options").open) $("story-options").close();
    message = action === "less" ? `Showing less ${state.topics[topic]} for 14 days.`
      : action === "reset" ? "Topic restored." : `Following ${state.topics[topic]}.`;
  } catch (error) {
    message = describeError(error);
    if ($("story-options").open) {
      $("options-error").textContent = message;
      $("options-error").hidden = false;
    }
    if ($("preferences").open) {
      $("settings-error").textContent = message;
      $("settings-error").hidden = false;
    }
  } finally {
    changing = false;
    render();
  }
}

function openStoryOptions(id) {
  const stories = view === "search" ? searchResults : view === "saved" ? state.saved : state.issue;
  selectedStory = stories.find(story => story.id === id);
  const topic = state.topics[selectedStory.topic];
  $("options-error").hidden = true;
  $("options-title").textContent = topic || "Story options";
  $("options-reason").textContent = document.querySelector(`[data-id="${id}"] .reason`).textContent;
  $("options-reason").hidden = !$("options-reason").textContent;
  $("mark-reading").textContent = state.opened?.includes(id) ? "Mark unread" : "Mark read";
  $("follow-topic").hidden = !topic || state.prefs.topics.includes(selectedStory.topic);
  $("follow-topic").textContent = `Follow ${topic}`;
  $("less-topic").hidden = !topic;
  $("less-topic").textContent = state.less?.[selectedStory.topic] ? "Restore topic" : "Show less for 14 days";
  $("story-options").showModal();
}

$("close-options").addEventListener("click", () => $("story-options").close());
$("mark-reading").addEventListener("click", () => {
  action(state.opened?.includes(selectedStory.id) ? "unread" : "read", selectedStory.id);
});
for (const id of ["follow-topic", "less-topic"]) {
  $(id).addEventListener("click", () => {
    const topic = selectedStory.topic;
    feedback(topic, id === "follow-topic" ? "follow" : state.less?.[topic] ? "reset" : "less");
  });
}

$("today-tab").addEventListener("click", () => { view = "today"; render(); window.scrollTo(0, 0); });
$("saved-tab").addEventListener("click", () => { view = "saved"; render(); window.scrollTo(0, 0); });
$("search-tab").addEventListener("click", () => {
  if (!state) return;
  view = "search";
  prepareSearchFilters();
  render();
  window.scrollTo(0, 0);
  if (!searchParameters && (!busy || state.updated)) findArticles();
});
$("search-form").addEventListener("submit", (event) => {
  event.preventDefault();
  findArticles();
});
$("search-more").addEventListener("click", () => findArticles(true));
$("settings").addEventListener("click", openSettings);
$("connect-assistant").addEventListener("click", () => changeConnection({operation:"add",
  host:$("assistant-host").value, directory:$("assistant-folder").value, label:$("assistant-label").value}));
$("sync-assistants").addEventListener("click", () => changeConnection({operation:"sync"}));
$("personalize-activity").addEventListener("change", (event) =>
  changeConnection({operation:"personalize", enabled:event.target.checked}));
$("close-preferences").addEventListener("click", () => $("preferences").close());
$("preferences").addEventListener("close", () => { clearChat(); resetPreview(); });
$("refresh").addEventListener("click", () => load(true, true));
$("undo").addEventListener("click", () => action("undo", undoId));
$("personal-note").addEventListener("input", () => {
  const dirty = $("personal-note").value !== savedNote;
  try {
    if (dirty) sessionStorage.setItem(draftKey, JSON.stringify({text:$("personal-note").value, previous:savedNote}));
    else sessionStorage.removeItem(draftKey);
  } catch { /* Saving through the local service is still available. */ }
  $("save-note").disabled = savingNote || !dirty;
  if (!savingNote) $("note-status").textContent = dirty ? "Unsaved changes" : "Only on this device";
});
$("note-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = $("personal-note").value;
  if (savingNote || text === savedNote) return;
  savingNote = true;
  $("save-note").disabled = true;
  $("note-status").textContent = "Saving…";
  try {
    const result = await api("note", { text, previous: savedNote });
    savedNote = result.note;
    state.note = savedNote;
    $("personal-note").dispatchEvent(new Event("input"));
    $("note-status").textContent = $("personal-note").value === savedNote
      ? "Saved on this device" : "Unsaved changes";
  } catch (error) {
    $("note-status").textContent = describeError(error);
  } finally {
    savingNote = false;
    $("save-note").disabled = $("personal-note").value === savedNote;
  }
});
$("explore").addEventListener("input", (event) => {
  const level = Number(event.target.value);
  updateExploreHint(level);
  queuePreview(level);
});
$("empty-action").addEventListener("click", () => {
  if (view === "saved") $("today-tab").click();
  else if ($("empty-action").textContent === "Reading settings") openSettings();
  else load(true, true);
});
function recordOpening(event) {
  const link = event.target.closest(".story-title, .original, .coverage a");
  if (!link) return;
  const id = link.closest(".story").dataset.id;
  if (state.opened?.includes(id)) return;
  api("action", {action:"read", id}).then(result => {
    state.opened = result.opened;
    render();
  }).catch(error => {
    message = describeError(error);
    render();
  });
}
$("stories").addEventListener("auxclick", event => {
  if (event.button === 1) recordOpening(event);
});
$("stories").addEventListener("click", (event) => {
  recordOpening(event);
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const id = button.closest(".story").dataset.id;
  if (button.dataset.action === "options") openStoryOptions(id);
  else action(button.dataset.action, id);
});

function downloadEdition() {
  const page = document.implementation.createHTMLDocument("Dawnfold — A personal newspaper");
  page.documentElement.lang = "en";
  const charset = page.createElement("meta");
  charset.setAttribute("charset", "utf-8");
  page.head.prepend(charset);
  const meta = page.createElement("meta");
  meta.name = "viewport";
  meta.content = "width=device-width, initial-scale=1, viewport-fit=cover";
  page.head.append(meta);
  const colorScheme = page.createElement("meta");
  colorScheme.name = "color-scheme";
  colorScheme.content = "light dark";
  page.head.append(colorScheme);
  const description = page.createElement("meta");
  description.name = "description";
  description.content = "Dawnfold — A personal newspaper";
  page.head.append(description);
  const styles = page.createElement("style");
  styles.textContent = `
    *, *::before, *::after { box-sizing: border-box; }
    :root {
      color-scheme: light dark;
      --bg: #faf6ed; --ink: #26231e; --body: #3f382e; --muted: #5f5648;
      --link: #5a4316; --rule: #978b77; --chip: #f0e7d4;
    }
    html { -webkit-text-size-adjust: 100%; text-size-adjust: 100%; background: var(--bg); }
    body {
      margin: 0 auto; max-width: 40rem; min-width: 0;
      padding: 1.25rem 1rem 2.5rem;
      padding: 1.25rem min(1rem, 4vw) 2.5rem;
      padding-top: max(1.25rem, calc(.75rem + env(safe-area-inset-top)));
      padding-right: max(min(1rem, 4vw), env(safe-area-inset-right));
      padding-bottom: max(2.5rem, calc(1.25rem + env(safe-area-inset-bottom)));
      padding-left: max(min(1rem, 4vw), env(safe-area-inset-left));
      background: var(--bg); color: var(--ink);
      font: 1rem/1.6 ui-monospace, Consolas, "Liberation Mono", monospace;
      overflow-wrap:anywhere;
    }
    header { padding: 0 0 1rem; border-bottom: 1px dashed var(--rule); text-align: center; color: var(--muted); font-size: .9rem; }
    header .tagline { margin: .2rem 0 .35rem; font-size: .8rem; letter-spacing: .02em; }
    h1 { margin: 0 0 .35rem; color: var(--ink); font-size: clamp(1.35rem, 6.5vw, 1.65rem); line-height: 1.2; letter-spacing: -.02em; text-align: center; }
    article { padding: 1rem 0 1.1rem; border-top: 1px dashed var(--rule); break-inside: avoid; page-break-inside: avoid; }
    article > small { display: block; color: var(--muted); font-size: .875rem; line-height: 1.5; }
    article h2 { margin: .45rem 0 .35rem; font-size: clamp(1.05rem, 3.8vw, 1.22rem); line-height: 1.4; letter-spacing: -.01em; text-wrap: pretty; overflow-wrap: anywhere; }
    article > p { margin: .55rem 0; color: var(--body); font-size: clamp(.9375rem, 2.6vw, 1rem); line-height: 1.6; text-wrap: pretty; overflow-wrap: anywhere; }
    article > a {
      display: block; width: 100%; max-width: 100%; min-height: 44px;
      margin: .65rem 0 .35rem; padding: .55rem .8rem;
      border: 1px solid var(--rule); border-radius: .45rem;
      background: var(--chip); color: var(--link);
      font-size: .9375rem; font-weight: 700; line-height: 1.45;
      text-decoration: underline; text-underline-offset: .18em; overflow-wrap: anywhere;
    }
    article > p:not(:first-of-type) { margin: .3rem 0 0; font-size: .9375rem; line-height: 1.45; }
    article > p:not(:first-of-type) a {
      display: block; min-height: 44px; max-width: 100%; padding: .5rem 0;
      color: var(--link); font-size: .9375rem; line-height: 1.5;
      text-decoration: underline; text-underline-offset: .18em; overflow-wrap: anywhere;
    }
    a { color: var(--link); }
    a:hover { text-decoration-thickness: 2px; }
    a:focus-visible { outline: 3px solid var(--link); outline-offset: 2px; border-radius: .2rem; }
    @media (max-width: 340px) {
      body {
        padding-top: max(1rem, calc(.6rem + env(safe-area-inset-top)));
        padding-right: max(min(.75rem, 4vw), env(safe-area-inset-right));
        padding-bottom: max(2rem, calc(1rem + env(safe-area-inset-bottom)));
        padding-left: max(min(.75rem, 4vw), env(safe-area-inset-left));
      }
      article { padding: .85rem 0 .95rem; }
      article > a { padding-inline: .6rem; }
    }
    @media (prefers-color-scheme: dark) {
      :root {
        color-scheme: dark;
        --bg: #14130f; --ink: #efe9db; --body: #ded6c6; --muted: #b8ae9c;
        --link: #f0cf8e; --rule: #5b5447; --chip: #211f19;
      }
    }
    @media (forced-colors: active) {
      article > a { border: 1px solid ButtonText; }
      a { color: LinkText; }
    }
    @media print {
      :root { color-scheme: light; --bg: #fff; --ink: #000; --body: #111; --muted: #333; --link: #000; --rule: #777; --chip: #fff; }
      html, body { background: #fff; }
      body { max-width: none; padding: 0; color: #000; font-size: 11pt; line-height: 1.45; }
      header { padding-bottom: .5rem; }
      h1 { font-size: 16pt; }
      article { padding: .65rem 0; break-inside: avoid; page-break-inside: avoid; }
      article h2 { font-size: 12pt; }
      article > small, article > p { font-size: 10pt; }
      article > p:not(:first-of-type) { margin-top: .2rem; }
      article > a, article > p:not(:first-of-type) a {
        display: inline; width: auto; min-height: 0; margin: 0; padding: 0;
        border: 0; border-radius: 0; background: none; color: #000;
        font-size: 10pt; line-height: 1.45; text-decoration: underline;
      }
    }`;
  page.head.append(styles);
  const header = page.createElement("header");
  const title = page.createElement("h1");
  title.textContent = "DAWNFOLD";
  const tagline = page.createElement("p");
  tagline.className = "tagline";
  tagline.textContent = "A personal newspaper";
  header.append(title, tagline, editionDate.format(new Date(state.day + "T12:00:00")));
  page.body.append(header);
  for (const item of state.issue) {
    const article = page.createElement("article");
    const info = page.createElement("small");
    info.append([state.topics[item.topic], sourceName(item.source)].join(" · ") + " · ");
    const date = page.createElement("time");
    const published = new Date(item.at * 1000);
    date.setAttribute("datetime", published.toISOString());
    date.textContent = shortDate.format(published);
    info.append(date);
    const heading = page.createElement("h2");
    heading.textContent = item.title;
    const summary = page.createElement("p");
    summary.textContent = item.summary;
    const link = page.createElement("a");
    link.href = item.url;
    link.rel = "noopener noreferrer";
    link.textContent = item.kind === "video" ? "Watch video ↗" : "Read original ↗";
    article.append(info, heading, summary, link);
    for (const coverage of item.coverage) {
      const related = page.createElement("a");
      related.href = coverage.url;
      related.rel = "noopener noreferrer";
      related.textContent = sourceName(coverage.source) + " · " + coverage.title;
      const line = page.createElement("p");
      line.append(related);
      article.append(line);
    }
    page.body.append(article);
  }
  const file = new Blob(["<!doctype html>", page.documentElement.outerHTML], {type:"text/html;charset=utf-8"});
  const download = document.createElement("a");
  download.href = URL.createObjectURL(file);
  download.download = `Dawnfold-${state.day}.html`;
  download.click();
  setTimeout(() => URL.revokeObjectURL(download.href), 60000);
}
$("export-edition").addEventListener("click", downloadEdition);
$("settings-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (changing || connectionChanging) return;
  const selected = (id) => [...$(id).querySelectorAll("input:checked")].map((box) => box.value);
  const keywords = $("keywords").value.split("\n").map(line => line.trim()).filter(Boolean);
  const error = keywords.length > 12 ? "Use up to 12 keywords or phrases."
    : keywords.some(term => term.length < 2 || term.length > 60) ? "Use 2 to 60 characters per line." : "";
  $("keywords").setCustomValidity(error);
  if (error) {
    $("keyword-settings").open = true;
    $("keywords").reportValidity();
    return;
  }
  const saved = await savePreferences({
    topics: selected("topics"), muted: selected("muted"), sources: selected("sources"),
    explore: Number($("explore").value),
    keywords,
  });
  if (saved) {
    $("preferences").close();
    message = "Reading settings saved.";
    undoId = "";
    render();
    if (state.refreshing) load();
  }
});
$("keywords").addEventListener("input", () => $("keywords").setCustomValidity(""));
$("interpret").addEventListener("click", async () => {
  const file = $("chat-file").files[0], button = $("interpret"), note = $("suggestion-note");
  button.disabled = true;
  note.hidden = false;
  note.textContent = "Looking for topics…";
  $("suggestions").replaceChildren();
  try {
    if (file?.size > 1000000) throw new Error("Choose a file under 1 MB or paste a few messages.");
    const text = file ? await file.text() : $("chat-text").value.trim();
    if (!text) throw new Error("Choose a file or paste your messages.");
    const { suggestions } = await api("interest", { text, source: $("chat-source").value });
    note.textContent = suggestions.length ? "Select the topics you want to follow, then save your settings."
      : "No topics found. You can select topics above.";
    for (const topic of suggestions) {
      const choice = document.createElement("button");
      choice.type = "button";
      choice.className = "outline";
      choice.textContent = state.topics[topic];
      const box = $("topics").querySelector(`[value="${topic}"]`);
      choice.setAttribute("aria-pressed", String(box.checked));
      choice.addEventListener("click", () => {
        box.checked = !box.checked;
        if (box.checked) $("muted").querySelector(`[value="${topic}"]`).checked = false;
        choice.setAttribute("aria-pressed", String(box.checked));
      });
      $("suggestions").append(choice);
    }
    clearChat();
  } catch (error) {
    note.textContent = describeError(error);
  } finally {
    button.disabled = false;
  }
});

async function checkDay() {
  if (!state || document.hidden || changing || connectionChanging || busy) return;
  if (state.day !== localDay()) load(false, true);
  else {
    const previous = state;
    let next;
    try { next = await api("issue"); }
    catch { return; }
    if (state !== previous || changing || connectionChanging || busy) return;
    state = next;
    if ($("preferences").open && JSON.stringify(next.connectionHealth) !== JSON.stringify(previous.connectionHealth)) {
      renderConnections();
    }
    if (next.refreshing) load();
    else if (["issue", "opened", "saved", "note", "skipped", "health", "prefs"].some(
      key => JSON.stringify(next[key]) !== JSON.stringify(previous[key])
    )) render();
  }
}
const desktopHost = location.pathname === "/desktop" ? window.chrome?.webview : null;
if (location.pathname === "/desktop") {
  document.documentElement.setAttribute("data-desktop", "");
}
if (desktopHost) {
  let entrance;
  const collapse = () => desktopHost.postMessage("collapse");
  $("desktop-collapse").hidden = false;
  $("desktop-collapse").addEventListener("click", collapse);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !document.querySelector("dialog[open]")) collapse();
  });
  desktopHost.addEventListener("message", (event) => {
    if (event.data !== "receipt-opened") return;
    $("main").focus({ preventScroll: true });
    entrance?.cancel();
    if (!matchMedia("(prefers-reduced-motion: reduce)").matches) {
      entrance = document.querySelector(".receipt").animate(
        [{ transform: "translateX(6px)", opacity: 0.72 }, { transform: "translateX(0)", opacity: 1 }],
        { duration: 420, easing: "cubic-bezier(.22,.65,.27,1)" },
      );
    }
    checkDay();
  });
}
document.addEventListener("visibilitychange", checkDay);
setInterval(checkDay, 60000);
load();
