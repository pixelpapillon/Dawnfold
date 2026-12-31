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
let pendingSettingsSave = false;
let historyRequest = 0;
let preview = null, previewTimer = 0, previewTicket = 0, previewAbort = null;
const draftKey = "patchcue.note.draft";
const previewDelay = 300;
const assistants = { opencode: "OpenCode", codex: "Codex", claude: "Claude Code" };
const fontSizeKey = "patchcue.fontSize";
const appearanceKey = "patchcue.appearance";
const appearanceValues = ["receipt", "editorial", "terminal", "quiet", "workspace"];
const layoutKey = "patchcue.storyLayouts";
const fontSizes = ["small", "standard", "large"];
const isDesktop = location.pathname === "/desktop";
if (isDesktop) document.documentElement.setAttribute("data-desktop", "");
const desktopHost = isDesktop ? window.chrome?.webview : null;
const nativeSetup = desktopHost && (window.dawnfoldWindows === true ||
  document.documentElement.hasAttribute("data-macos"));
let persistedFontSize = "standard";
let persistedAppearance = "receipt";
let persistedLayouts = readLayouts();
let draftLayouts = {...persistedLayouts};

function applyFontSize(size) {
  size = fontSizes.includes(size) ? size : "standard";
  document.documentElement.dataset.fontSize = size;
  const input = document.querySelector(`input[name="font-size"][value="${size}"]`);
  if (input) input.checked = true;
}

function readFontSize() {
  try { return localStorage.getItem(fontSizeKey) || "standard"; }
  catch { return "standard"; }
}

function persistFontSize(size) {
  try { localStorage.setItem(fontSizeKey, size); } catch { /* Storage may be blocked in an embedded reader. */ }
}

function validAppearance(value) {
  return appearanceValues.includes(value) ? value : "receipt";
}

function applyAppearance(style) {
  const value = validAppearance(style);
  document.documentElement.dataset.style = value;
  const input = document.querySelector(`input[name="appearance"][value="${value}"]`);
  if (input) input.checked = true;
  applyStoryLayout(draftLayouts[value]);
}

function readLayouts() {
  try {
    const stored = JSON.parse(localStorage.getItem(layoutKey));
    return Object.fromEntries(appearanceValues.map(style =>
      [style, stored?.[style] === "headlines" ? "headlines" : "full"]));
  } catch { return {}; }
}

function applyStoryLayout(layout) {
  const value = layout === "headlines" ? "headlines" : "full";
  document.documentElement.dataset.layout = value;
  const input = document.querySelector(`input[name="story-layout"][value="${value}"]`);
  input.checked = true;
}

function readAppearance() {
  try { return validAppearance(localStorage.getItem(appearanceKey)); }
  catch { return "receipt"; }
}

function persistAppearance(style) {
  try { localStorage.setItem(appearanceKey, validAppearance(style)); }
  catch { /* Storage may be blocked in an embedded reader. */ }
}

persistedAppearance = readAppearance();
applyAppearance(persistedAppearance);

async function api(route, data, timeout = 28000) {
  const options = data === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
  };
  const response = await fetch("/api/" + route, { ...options, signal: AbortSignal.timeout(timeout) });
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
  $("general-fill-field").hidden = level !== 0;
  $("explore-note").textContent = level === 0 ? "Show followed topics and world news. Project interests can still apply."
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
  const topic = state.topics[item.topic] || state.topics[item.topics?.[0]] || "News";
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
    explore: item.discovery === "variety" ? `Why this story · A chance to explore ${topic}.`
      : item.discovery === "adjacent" && state.topics[item.via]
        ? `Why this story · ${topic} is related to ${state.topics[item.via]}.`
        : `Why this story · Explore ${topic} beyond your followed topics.`,
    follow: item.project ? `Why this story · You follow ${topic}, a topic in your recent work on ${item.project}.`
      : `Why this story · You follow ${topic}.`,
    recurring: `Why this story · ${topic} has come up repeatedly in your conversations.`,
    keyword: item.keyword ? `Why this story · Matches “${item.keyword}” in your interests.`
      : "Why this story · Matched one of your interests.",
    project: item.projectMatch ? `Why this story · ${item.projectMatch.term} came up in ${item.projectMatch.label}.`
      : "Why this story · Selected using project interests.",
    reading: `Why this story · Your reading and bookmarks suggest an interest in ${topic}.`,
    world: "Why this story · World coverage, independent of your interests.",
    edition: `Why this story · Recent coverage in ${topic}.`,
  })[item.reason] || "";
  const toggle = node.querySelector(".summary-toggle");
  const details = node.querySelector(".story-details");
  details.id = `summary-${item.id}`;
  toggle.setAttribute("aria-controls", details.id);
  if (item.followup?.url && item.followup?.title) {
    const note = node.querySelector(".followup");
    note.hidden = false;
    note.querySelector("a").href = item.followup.url;
    note.querySelector("a").textContent = item.followup.title;
  }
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
  if (item.coverage?.length) {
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
  const gap = $("edition-gap");
  gap.hidden = view !== "today" || busy || !stories.length || !state.editionInfo?.missing;
  gap.textContent = state.editionInfo?.reason === "scope"
    ? "Some places are open within your reading scope. Enable regular news in Settings to fill them."
    : "A shorter edition today. There aren’t enough eligible reports to fill six places.";
  const readCount = stories.filter((story) => state.opened?.includes(story.id)).length;
  const count = String(stories.length).padStart(2, "0");
  $("issue-count").textContent = isSearch ? count + " results shown"
    : busy && !stories.length && !isSaved ? "Fetching"
      : readCount ? `${readCount} of ${stories.length} read` : count + " total";
  const list = $("stories");
  const expanded = new Set([...list.querySelectorAll("details[open]")].map(node => node.closest(".story").dataset.id));
  const summaries = new Set([...list.querySelectorAll('.summary-toggle[aria-expanded="true"]')]
    .map(node => node.closest(".story").dataset.id));
  const focused = list.contains(document.activeElement) ? document.activeElement : null;
  const focusId = focused?.closest(".story")?.dataset.id;
  const focusTarget = focused?.matches(".original, .story-title") ? "." + focused.className
    : focused?.matches("a") ? `a[href="${CSS.escape(focused.getAttribute("href"))}"]` : focused?.tagName;
  const nodes = stories.map(makeStory);
  for (const node of nodes) {
    if (expanded.has(node.dataset.id)) node.querySelector("details").open = true;
    if (summaries.has(node.dataset.id)) setSummary(node.querySelector(".summary-toggle"), true);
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
  if (!isSaved && !isSearch) renderReadingHistory();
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

function setSummary(button, expanded) {
  button.setAttribute("aria-expanded", String(expanded));
  button.textContent = expanded ? "Hide summary" : "Show summary";
}

function storyLink(story) {
  const link = document.createElement("a");
  link.textContent = story.title;
  try {
    const url = new URL(story.url);
    if (["https:", "http:"].includes(url.protocol)) link.href = url.href;
  } catch { /* Older archived entries may be missing a URL. */ }
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function renderReadingHistory() {
  const editions = state.editions || [];
  const tracked = Array.isArray(state.tracking) ? state.tracking : [];
  const past = editions.filter(edition => edition.day !== state.day)
    .sort((a, b) => b.day.localeCompare(a.day));
  $("past-editions").hidden = !past.length;
  $("tracked-stories").hidden = !tracked.length;
  $("past-editions-list").replaceChildren(...past.map(edition => {
    const row = document.createElement("li");
    const button = document.createElement("button");
    button.className = "outline";
    button.type = "button";
    button.textContent = editionDate.format(new Date(edition.day + "T12:00:00"));
    button.addEventListener("click", () => showPastEdition(edition.day));
    row.append(button);
    return row;
  }));
  $("tracked-stories-list").replaceChildren(...tracked.map(story => {
    const row = document.createElement("li");
    const label = document.createElement("div");
    label.append(storyLink(story));
    const button = document.createElement("button");
    button.className = "outline";
    button.type = "button";
    button.textContent = "Untrack";
    button.setAttribute("aria-label", `Untrack ${story.title}`);
    button.addEventListener("click", () => action("untrack", story.id));
    row.append(label, button);
    return row;
  }));
}

async function showPastEdition(day) {
  const request = ++historyRequest;
  const dialog = $("past-edition");
  const status = $("past-edition-status");
  const download = $("past-edition-download");
  download.hidden = true;
  $("past-edition-title").textContent = editionDate.format(new Date(day + "T12:00:00"));
  status.hidden = false;
  status.textContent = "Loading edition…";
  const list = $("past-edition-stories");
  list.replaceChildren();
  dialog.showModal();
  try {
    const edition = await api(`history?day=${encodeURIComponent(day)}`);
    if (!dialog.open || request !== historyRequest || edition.day !== day) return;
    list.replaceChildren(...edition.stories.map(story => {
      const row = document.createElement("li");
      row.append(storyLink(story));
      if (story.summary) {
        const summary = document.createElement("p");
        summary.textContent = story.summary;
        row.append(summary);
      }
      const compare = document.createElement("button");
      compare.type = "button";
      compare.className = "report-link";
      compare.textContent = "Compare reports";
      compare.addEventListener("click", () => reportComparison.open(story, day));
      row.append(compare);
      return row;
    }));
    status.hidden = true;
    if (edition.stories.length) {
      download.href = `/api/edition?day=${encodeURIComponent(day)}`;
      download.download = `Dawnfold-${day}.json`;
      download.hidden = false;
    }
  } catch (error) {
    if (dialog.open && request === historyRequest) status.textContent = describeError(error);
  }
}

$("close-past-edition").addEventListener("click", () => $("past-edition").close());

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
      message = sources.length && sources.every((source) => source.status === "error")
        ? "Sources are unavailable. Any recent cached stories are still readable." : "";
    }
  } catch (error) {
    connectionError = describeError(error);
    message = connectionError;
  } finally {
    busy = false;
    render();
    if (view === "search" && !searchParameters) findArticles();
    showWelcome();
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
  const actions = Array.isArray(action) ? action : [{operation, label: action}];
  for (const item of actions) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "outline";
    button.textContent = item.label;
    button.setAttribute("aria-label", `${item.label}: ${title}`);
    button.disabled = connectionChanging;
    button.addEventListener("click", () => changeConnection({operation: item.operation, id: item.id || ident}));
    row.append(button);
  }
  row.prepend(description);
  container.append(row);
}

function updateConnectionForm() {
  const hasHost = Boolean($("assistant-host").value);
  const hasFolder = Boolean($("assistant-folder").value.trim());
  $("connect-assistant").disabled = !state?.activity || connectionChanging || !hasHost || !hasFolder;
}

function renderConnections() {
  const connections = state.connections || [];
  $("assistant-list").replaceChildren();
  $("project-list").replaceChildren();
  const unavailable = !state.activity;
  updateConnectionForm();
  $("sync-assistants").disabled = unavailable || connectionChanging || !connections.length;
  if (!connectionChanging) {
    $("personalize-activity").checked = state.activityPersonalize;
    $("personalize-status").textContent = `Status: ${state.activityPersonalize ? "On" : "Off"}`;
  }
  $("personalize-activity").disabled = unavailable || connectionChanging;
  if (unavailable) {
    $("assistant-status").hidden = false;
    $("assistant-status").textContent = "Restart the local Dawnfold service to connect assistants.";
    return;
  }
  for (const item of connections) {
    const report = state.connectionHealth[item.id];
    const paused = (state.pausedConnections || []).includes(item.id);
    const pending = (state.pendingConnections || []).includes(item.id);
    const status = pending ? "Confirm this folder to resume reading" : paused ? "Reading paused · historical interests remain available for the daily edition"
      : report?.status === "ready" ? "Checked " + fullDate.format(report.checked * 1000)
      : report?.status === "empty" ? (item.host === "codex"
        ? "No recent messages in this folder for the current Codex account"
        : "No recent messages found in this folder")
      : report?.status === "unavailable" ? "Unavailable · previous signals kept" : "Waiting to sync";
    connectionRow($("assistant-list"), `${assistants[item.host]} · ${item.label}`,
      `${status} · ${item.root}`, "remove", item.id, [
        pending ? {operation: "authorize", label: "Confirm folder"}
          : {operation: paused ? "resume" : "pause", label: paused ? "Resume reading" : "Pause reading"},
        {operation: "remove", label: "Disconnect"},
      ]);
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
    const row = $("project-list").lastElementChild;
    const terms = (project.interests || []).filter((interest) =>
      interest.editable && (interest.known || interest.state === "pinned"));
    if (terms.length) {
      const details = document.createElement("details");
      details.className = "project-terms";
      const heading = document.createElement("summary");
      heading.textContent = "Project interests";
      details.append(heading);
      for (const interest of terms) {
        const entry = document.createElement("div");
        const term = document.createElement("span");
        term.textContent = interest.term;
        entry.append(term);
        for (const [choice, label] of interest.state === "ignored" || interest.state === "pinned"
          ? [["reset", interest.state === "ignored" ? "Restore" : "Unpin"]]
          : [["pin", "Pin"], ["ignore", "Ignore"]]) {
          const button = document.createElement("button");
          button.type = "button";
          button.className = "report-link";
          button.textContent = label;
          button.disabled = connectionChanging;
          button.setAttribute("aria-label", label + " " + interest.term);
          button.addEventListener("click", () => changeConnection({
            operation: "interest", project: project.id, term: interest.term, choice,
          }));
          entry.append(button);
        }
        details.append(entry);
      }
      row.append(details);
    }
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
      pause:"Reading paused. Historical interests remain available for the daily edition.",
      resume:"Reading resumed. Sync can continue for this folder.", sync:"Sync requested.",
      complete:"Project marked complete.", reopen:"Project marked open.",
      authorize:"Folder confirmed. Sync started.", interest:"Project interest updated.",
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

const welcomeKey = window.dawnfoldWindows === true ? "patchcue.windowsWelcome" : "patchcue.macWelcome";
let welcomeShown = false;

function showWelcome() {
  if (welcomeShown || !state || busy || !nativeSetup) return;
  if (state.connections?.length || state.readingModel?.provider !== "off" ||
      state.saved?.length || state.opened?.length || document.querySelector("dialog[open]")) return;
  welcomeShown = true;
  try {
    if (localStorage.getItem(welcomeKey)) return;
  } catch { /* A private web view can still show the welcome once per page. */ }
  $("welcome-dialog").showModal();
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
  $("general-fill").checked = state.prefs.generalFill === true;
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
  readingModel.showSettingSummary();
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
    message = ({ save: "Story saved.", unsave: "Story removed from Saved.",
      track: "Watching for related stories in future editions.", untrack: "Story tracking stopped.", hide: "Story skipped.",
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
    if (["save", "unsave", "track", "untrack"].includes(name)) {
      const control = name === "track" || name === "untrack" ? '[data-action="options"]' : "[aria-pressed]";
      const target = document.querySelector(`[data-id="${id}"] ${control}`);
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
  $("track-story").hidden = !Array.isArray(state.tracking);
  $("track-story").textContent = state.tracking?.some(story => story.id === id)
    ? "Stop tracking" : "Track this story";
  $("follow-topic").hidden = !topic || state.prefs.topics.includes(selectedStory.topic);
  $("follow-topic").textContent = `Follow ${topic}`;
  $("less-topic").hidden = !topic;
  $("less-topic").textContent = state.less?.[selectedStory.topic] ? "Restore topic" : "Show less for 14 days";
  $("story-options").showModal();
}

$("compare-evidence").addEventListener("click", () => {
  const story = selectedStory;
  if (!story) return;
  $("story-options").close();
  reportComparison.open(story);
});
$("close-options").addEventListener("click", () => $("story-options").close());
$("mark-reading").addEventListener("click", () => {
  action(state.opened?.includes(selectedStory.id) ? "unread" : "read", selectedStory.id);
});
$("track-story").addEventListener("click", () => {
  const id = selectedStory.id;
  action(state.tracking?.some(story => story.id === id) ? "untrack" : "track", id);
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
const welcome = $("welcome-dialog");
welcome.addEventListener("close", () => {
  try { localStorage.setItem(welcomeKey, "seen"); } catch { /* Storage unavailable. */ }
});
$("welcome-close").addEventListener("click", () => welcome.close());
$("welcome-read").addEventListener("click", () => welcome.close());
$("welcome-model").addEventListener("click", () => {
  welcome.close();
  $("open-reading-model").click();
});
$("welcome-project").addEventListener("click", () => {
  welcome.close();
  $("assistant-settings").open = true;
  openSettings();
  $("assistant-host").focus();
  $("assistant-settings").scrollIntoView({block: "start"});
});
$("connect-assistant").addEventListener("click", () => changeConnection({operation:"add",
  host:$("assistant-host").value, directory:$("assistant-folder").value, label:$("assistant-label").value}));
$("sync-assistants").addEventListener("click", () => changeConnection({operation:"sync"}));
$("personalize-activity").addEventListener("change", (event) =>
  changeConnection({operation:"personalize", enabled:event.target.checked}));
$("assistant-host").addEventListener("change", updateConnectionForm);
$("assistant-folder").addEventListener("input", updateConnectionForm);
$("close-preferences").addEventListener("click", () => {
  if (!pendingSettingsSave) $("preferences").close();
});
$("preferences").addEventListener("cancel", event => {
  if (pendingSettingsSave) event.preventDefault();
});
$("preferences").addEventListener("close", () => {
  clearChat();
  resetPreview();
  if (isDesktop) applyFontSize(persistedFontSize);
  draftLayouts = {...persistedLayouts};
  applyAppearance(persistedAppearance);
});
if (isDesktop) {
  $("desktop-text-size").hidden = false;
  persistedFontSize = readFontSize();
  applyFontSize(persistedFontSize);
  for (const input of document.querySelectorAll('input[name="font-size"]')) {
    input.addEventListener("change", () => applyFontSize(input.value));
  }
}
for (const input of document.querySelectorAll('input[name="appearance"]')) {
  input.addEventListener("change", () => applyAppearance(input.value));
}
for (const input of document.querySelectorAll('input[name="story-layout"]')) {
  input.addEventListener("change", () => {
    draftLayouts[document.documentElement.dataset.style] = input.value;
    applyStoryLayout(input.value);
  });
}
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
  const link = event.target.closest(".story-title, .original");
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
  const summary = event.target.closest(".summary-toggle");
  if (summary) {
    setSummary(summary, summary.getAttribute("aria-expanded") !== "true");
    return;
  }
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
  pendingSettingsSave = true;
  $("settings-content").inert = true;
  let saved;
  try {
    saved = await savePreferences({
      topics: selected("topics"), muted: selected("muted"), sources: selected("sources"),
      explore: Number($("explore").value),
      ...($("general-fill").checked ? {generalFill: true} : {}),
      keywords,
    });
  } finally {
    pendingSettingsSave = false;
    $("settings-content").inert = false;
  }
  if (saved) {
    if (isDesktop) {
      persistedFontSize = document.documentElement.dataset.fontSize || "standard";
      persistFontSize(persistedFontSize);
    }
    persistedAppearance = validAppearance(document.documentElement.dataset.style);
    persistAppearance(persistedAppearance);
    persistedLayouts = {...draftLayouts};
    try { localStorage.setItem(layoutKey, JSON.stringify(persistedLayouts)); }
    catch { /* Storage may be blocked in an embedded reader. */ }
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
    const { suggestions, days, directions } = await api("interest", { text, source: $("chat-source").value });
    note.textContent = suggestions.length ? "Select the topics you want to follow, then save your settings."
      : "No topics found. You can select topics above.";
    if (days && directions?.length) {
      note.textContent += ` Recent activity · ${days} ${days === 1 ? "day" : "days"} · ${directions.join(" · ")}`;
    }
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
    else if (["issue", "opened", "saved", "note", "skipped", "health", "prefs", "tracking", "editions"].some(
      key => JSON.stringify(next[key]) !== JSON.stringify(previous[key])
    )) render();
  }
}
if (desktopHost) {
  // Give the native WebView a focus target before its panel becomes active.
  if (nativeSetup) {
    $("main").focus({ preventScroll: true });
    $("choose-project").hidden = false;
    $("choose-project").addEventListener("click", () => desktopHost.postMessage("choose-project"));
  }
  const collapse = () => desktopHost.postMessage("collapse");
  $("desktop-collapse").hidden = false;
  $("desktop-collapse").addEventListener("click", collapse);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !document.querySelector("dialog[open]")) collapse();
  });
  desktopHost.addEventListener("message", (event) => {
    if (event.data?.type === "project-folder" && typeof event.data.path === "string" &&
        $("preferences").open && $("assistant-settings").open) {
      $("assistant-folder").value = event.data.path;
      updateConnectionForm();
      $("assistant-folder").focus();
      return;
    }
    if (event.data !== "receipt-opened") return;
    $("main").focus({ preventScroll: true });
    checkDay();
  });
}
document.addEventListener("visibilitychange", checkDay);
setInterval(checkDay, 60000);
const readingModel = wireReadingModel({
  api, describeError,
  getProfile: () => state?.readingModel,
  setProfile: (profile) => { state.readingModel = profile; render(); },
});
const reportComparison = wireReportComparison({api, describeError, storyLink, sourceName});
load();
