/* Dawnfold Desk: archive, saved stories and search over the local API. */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const VIEW_COPY = {
    archive: {
      title: "Archive",
      description: "Every story kept in the local archive, newest first. Narrow the list by topic, source or date.",
    },
    saved: {
      title: "Saved",
      description: "Stories you bookmarked to read later.",
    },
    search: {
      title: "Search",
      description: "Search titles and summaries in the local archive, then narrow by topic, source or date.",
    },
  };

  const shortDate = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric" });
  const fullDate = new Intl.DateTimeFormat("en-US", { dateStyle: "medium", timeStyle: "short" });
  const editionDay = new Intl.DateTimeFormat("en-US", { dateStyle: "medium" });
  const wideQuery = window.matchMedia("(min-width: 980px)");

  const tabs = { archive: $("tab-archive"), saved: $("tab-saved"), search: $("tab-search") };
  const filterInputs = [$("query"), $("filter-topic"), $("filter-source"), $("filter-days")];
  const listNode = $("stories");

  let snapshot = null;
  let view = "archive";
  let selectedId = "";
  let loadingIssue = false;
  let issueError = "";
  let issueSeq = 0;
  let actionBusy = false;
  let filtersPopulated = false;
  let stateAction = "";
  let lastDetailId = "";
  let focusFirstAfterLoad = false;
  let noticeTimer = 0;
  const viewData = {
    archive: newViewData(),
    search: newViewData(),
  };

  function newViewData() {
    return {
      items: [],
      params: null,
      hasMore: false,
      loading: false,
      loadingMore: false,
      loaded: false,
      error: "",
      seq: 0,
    };
  }

  /* ---------- Text, links and snapshot sanitising ---------- */

  function text(value) {
    return typeof value === "string" ? value : value == null ? "" : String(value);
  }

  function truncate(value, limit) {
    const clean = text(value).replace(/\s+/g, " ").trim();
    return clean.length > limit ? clean.slice(0, limit - 1).trimEnd() + "…" : clean;
  }

  function safeUrl(value) {
    if (typeof value !== "string") return "";
    const candidate = value.trim();
    if (!/^https?:\/\//i.test(candidate)) return "";
    try {
      const parsed = new URL(candidate);
      if ((parsed.protocol === "http:" || parsed.protocol === "https:") && parsed.hostname && !parsed.username && !parsed.password) {
        return parsed.href;
      }
    } catch {
      /* Unusable links are hidden instead of reaching an href. */
    }
    return "";
  }

  function normalizeCoverage(rows) {
    if (!Array.isArray(rows)) return [];
    const coverage = [];
    for (const row of rows) {
      if (!row || typeof row !== "object") continue;
      const url = safeUrl(row.url);
      const title = text(row.title).trim();
      if (!url || !title) continue;
      coverage.push({ url, title: truncate(title, 300), source: text(row.source) });
      if (coverage.length === 6) break;
    }
    return coverage;
  }

  function normalizeStory(raw) {
    if (!raw || typeof raw !== "object") return null;
    const id = text(raw.id);
    const title = text(raw.title).trim();
    if (!id || !title) return null;
    const topics = Array.isArray(raw.topics)
      ? raw.topics.filter((item) => typeof item === "string") : [];
    const numericAt = Number(raw.at);
    return {
      id,
      title,
      summary: text(raw.summary).trim(),
      url: safeUrl(raw.url),
      source: text(raw.source),
      at: Number.isFinite(numericAt) ? Math.floor(numericAt) : 0,
      kind: raw.kind === "video" ? "video" : "article",
      topic: typeof raw.topic === "string" && raw.topic ? raw.topic : (topics[0] || ""),
      topics,
      coverage: normalizeCoverage(raw.coverage),
    };
  }

  /* Keep only public, displayable fields; private context never enters the view. */
  function adoptSnapshot(payload) {
    const source = payload && typeof payload === "object" ? payload : {};
    const topics = {};
    if (source.topics && typeof source.topics === "object" && !Array.isArray(source.topics)) {
      for (const [key, label] of Object.entries(source.topics)) {
        if (typeof label === "string") topics[key] = label;
      }
    }
    const sources = {};
    if (source.sources && typeof source.sources === "object" && !Array.isArray(source.sources)) {
      for (const [key, entry] of Object.entries(source.sources)) {
        if (entry && typeof entry === "object" && typeof entry.name === "string") {
          sources[key] = entry.name;
        }
      }
    }
    const archivedSources = {};
    if (source.archivedSources && typeof source.archivedSources === "object"
        && !Array.isArray(source.archivedSources)) {
      for (const [key, label] of Object.entries(source.archivedSources)) {
        if (typeof label === "string") archivedSources[key] = label;
      }
    }
    const stories = (value) => (Array.isArray(value)
      ? value.map(normalizeStory).filter(Boolean) : []);
    const updated = Number(source.updated);
    return {
      day: typeof source.day === "string" ? source.day : "",
      updated: Number.isFinite(updated) ? updated : 0,
      topics,
      sources,
      archivedSources,
      saved: stories(source.saved),
      opened: Array.isArray(source.opened)
        ? source.opened.filter((id) => typeof id === "string") : [],
    };
  }

  /* ---------- API ---------- */

  function api(route, data) {
    const options = data === undefined
      ? { method: "GET", cache: "no-store" }
      : {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      };
    const timeout = typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function"
      ? AbortSignal.timeout(20000) : undefined;
    return fetch("/api/" + route, { ...options, signal: timeout }).then(async (response) => {
      let payload = null;
      try { payload = await response.json(); } catch { payload = null; }
      if (!response.ok) {
        const message = payload && typeof payload.error === "string"
          ? payload.error.trim() : "";
        throw new Error(message || "The local service couldn't complete that request.");
      }
      if (!payload || typeof payload !== "object") {
        throw new Error("The local service sent an unreadable reply.");
      }
      return payload;
    });
  }

  function describeError(error) {
    if (!error) return "Something went wrong. Try again.";
    if (error.name === "TimeoutError") {
      return "The local service took too long to answer. Try again.";
    }
    if (error.name === "AbortError") return "The request was interrupted. Try again.";
    if (error instanceof TypeError) {
      return "Dawnfold couldn't reach its local service on this device. Make sure it is running, then try again.";
    }
    const message = typeof error.message === "string" ? error.message.trim() : "";
    return message && message.length <= 300 ? message : "Something went wrong. Try again.";
  }

  /* ---------- Formatting and lookups ---------- */

  function setTime(node, seconds, withTitle = true) {
    const value = Number(seconds);
    const date = new Date(value * 1000);
    if (Number.isFinite(value) && value > 0 && !Number.isNaN(date.getTime())) {
      node.dateTime = date.toISOString();
      node.textContent = shortDate.format(date);
      if (withTitle) node.title = fullDate.format(date);
      else node.removeAttribute("title");
    } else {
      node.removeAttribute("datetime");
      node.removeAttribute("title");
      node.textContent = "Date unknown";
    }
  }

  function formatDay(day) {
    if (typeof day !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(day)) return "Today";
    const date = new Date(day + "T12:00:00");
    return Number.isNaN(date.getTime()) ? "Today" : editionDay.format(date);
  }

  function sourceName(key) {
    if (snapshot && key) {
      const name = snapshot.sources[key] || snapshot.archivedSources[key];
      if (name) return name;
    }
    return text(key) || "Unknown source";
  }

  function topicName(story) {
    const key = story.topic || (story.topics && story.topics[0]) || "";
    if (snapshot && key && snapshot.topics[key]) return snapshot.topics[key];
    return text(key);
  }

  function currentItems() {
    if (!snapshot) return [];
    if (view === "saved") return snapshot.saved;
    return viewData[view].items;
  }

  function findStory(id) {
    if (!id) return null;
    return currentItems().find((story) => story.id === id) || null;
  }

  function isSavedId(id) {
    return Boolean(snapshot && snapshot.saved.some((story) => story.id === id));
  }

  function isOpenedId(id) {
    return Boolean(snapshot && snapshot.opened.includes(id));
  }

  function cardFor(id) {
    for (const node of listNode.children) {
      if (node.dataset.id === id) return node;
    }
    return null;
  }

  function readFilters() {
    return {
      query: view === "search" ? $("query").value.trim() : "",
      topic: $("filter-topic").value,
      source: $("filter-source").value,
      days: Number($("filter-days").value) || 0,
    };
  }

  function filtersActive() {
    return Boolean(
      $("filter-topic").value || $("filter-source").value
      || Number($("filter-days").value)
      || (view === "search" && $("query").value.trim())
    );
  }

  function sameParams(first, second) {
    return Boolean(
      first && second
      && first.query === second.query
      && first.topic === second.topic
      && first.source === second.source
      && first.days === second.days
    );
  }

  /* ---------- Building blocks ---------- */

  function setSummary(node, summary) {
    node.textContent = summary || "No summary provided by the publisher.";
    node.classList.toggle("is-missing", !summary);
  }

  function applyLink(link, story) {
    if (story.url) {
      link.hidden = false;
      link.href = story.url;
      link.textContent = story.kind === "video" ? "Watch video ↗" : "Read original ↗";
    } else {
      link.hidden = true;
      link.removeAttribute("href");
      link.textContent = "";
    }
  }

  function applyBookmark(button, saved, title) {
    button.textContent = saved ? "Saved" : "Save";
    button.setAttribute("aria-pressed", String(saved));
    button.setAttribute("aria-label",
      (saved ? "Saved, remove from saved: " : "Save story: ") + truncate(title || "story", 90));
    button.disabled = !snapshot;
  }

  function buildCard(story) {
    const node = $("card-template").content.firstElementChild.cloneNode(true);
    const saved = isSavedId(story.id);
    const opened = isOpenedId(story.id);
    node.dataset.id = story.id;
    node.classList.toggle("is-read", opened);
    node.classList.toggle("is-selected", story.id === selectedId);

    const topic = topicName(story);
    const topicNode = node.querySelector(".card-topic");
    topicNode.textContent = topic;
    topicNode.hidden = !topic;
    node.querySelector(".card-source").textContent = sourceName(story.source);
    setTime(node.querySelector(".card-time"), story.at);
    node.querySelector(".card-flag").hidden = !opened;

    const select = node.querySelector(".card-select");
    select.textContent = story.title;
    if (story.id === selectedId) select.setAttribute("aria-current", "true");

    setSummary(node.querySelector(".card-summary"), story.summary);
    applyLink(node.querySelector(".card-link"), story);
    applyBookmark(node.querySelector(".bookmark"), saved, story.title);
    return node;
  }

  /* ---------- Notices ---------- */

  function clearNotice() {
    if (noticeTimer) {
      clearTimeout(noticeTimer);
      noticeTimer = 0;
    }
    const node = $("notice");
    node.hidden = true;
    node.textContent = "";
    node.classList.remove("is-error");
  }

  function setNotice(message, isError = false) {
    if (noticeTimer) {
      clearTimeout(noticeTimer);
      noticeTimer = 0;
    }
    const node = $("notice");
    const clean = text(message).trim();
    node.textContent = clean;
    node.classList.toggle("is-error", Boolean(isError));
    node.hidden = !clean;
    if (clean && !isError) {
      noticeTimer = setTimeout(() => {
        noticeTimer = 0;
        if (node.textContent === clean) {
          node.hidden = true;
          node.textContent = "";
        }
      }, 6000);
    }
  }

  /* ---------- Rendering ---------- */

  function renderChrome() {
    const ready = Boolean(snapshot);
    const loadingList = ready && view !== "saved" && viewData[view].loading;
    const loadingMore = ready && view !== "saved" && viewData[view].loadingMore;
    $("main").setAttribute("aria-busy", String(loadingIssue || loadingList || loadingMore));
    for (const [name, button] of Object.entries(tabs)) {
      button.disabled = !ready;
      if (name === view) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    }
    const copy = VIEW_COPY[view];
    if ($("view-title").textContent !== copy.title) $("view-title").textContent = copy.title;
    $("view-description").textContent = copy.description;
    $("list-heading").textContent = view === "saved" ? "Saved stories"
      : view === "search" ? "Search results" : "Archive stories";
    $("edition-date").textContent = snapshot && snapshot.day ? formatDay(snapshot.day) : "Today";
    $("saved-count").textContent = ready && snapshot.saved.length
      ? String(snapshot.saved.length) : "";

    const isSaved = view === "saved";
    const isSearch = view === "search";
    $("filters").hidden = isSaved;
    $("query-field").hidden = !isSearch;
    $("apply-filters").hidden = isSearch;
    $("apply-filters").disabled = !ready;
    $("search-submit").disabled = !ready;
    $("clear-filters").hidden = !ready || isSaved || !filtersActive();
    for (const input of filterInputs) input.disabled = !ready;
  }

  function renderState(show, title, description, label, isError, isBusy) {
    const node = $("state");
    node.hidden = !show;
    node.classList.toggle("is-error", Boolean(isError));
    node.setAttribute("role", isError ? "alert" : "status");
    if (!show) return;
    $("state-title").textContent = title;
    $("state-description").textContent = description;
    $("state-action").hidden = !label;
    $("state-action").textContent = label;
    $("state-action").disabled = Boolean(isBusy);
  }

  function renderList() {
    const active = document.activeElement;
    let focusInfo = null;
    if (active && listNode.contains(active)) {
      const card = active.closest(".card");
      const cls = active.classList.contains("card-select") ? "card-select"
        : active.classList.contains("card-link") ? "card-link"
          : active.classList.contains("bookmark") ? "bookmark" : "";
      if (card && cls) focusInfo = { id: card.dataset.id, cls };
    }

    const ready = Boolean(snapshot);
    const isSaved = view === "saved";
    const data = isSaved ? null : viewData[view];
    const items = ready ? currentItems() : [];
    let showState = false;
    let stateTitle = "";
    let stateNote = "";
    let stateLabel = "";
    let stateError = false;
    let stateBusy = false;
    stateAction = "";

    if (!ready) {
      showState = true;
      if (loadingIssue || !issueError) {
        stateBusy = true;
        stateTitle = "Opening the Desk";
        stateNote = "Loading stories kept on this device.";
      } else {
        stateError = true;
        stateTitle = "The Desk is offline";
        stateNote = issueError;
        stateLabel = "Try again";
        stateAction = "retry-issue";
      }
    } else if (isSaved) {
      if (!items.length) {
        showState = true;
        stateTitle = "Nothing saved yet";
        stateNote = "Bookmark a story in the archive or during your daily read to keep it here.";
        stateLabel = "Browse the archive";
        stateAction = "browse-archive";
      }
    } else if (data.loading) {
      showState = true;
      stateBusy = true;
      stateTitle = view === "search" ? "Searching the archive" : "Loading the archive";
      stateNote = view === "search"
        ? "Looking for matching stories on this device."
        : "Gathering recently published stories from the local archive.";
    } else if (data.error) {
      showState = true;
      stateError = true;
      stateTitle = view === "search" ? "Search is unavailable" : "The archive is unavailable";
      stateNote = data.error;
      stateLabel = "Try again";
      stateAction = "retry-view";
    } else if (data.loaded && !items.length) {
      showState = true;
      const params = data.params || { query: "", topic: "", source: "", days: 0 };
      if (params.query || params.topic || params.source || params.days) {
        stateTitle = view === "search" ? "No stories match your search" : "No stories match these filters";
        stateNote = "Try fewer words, a broader topic or a wider date range.";
        stateLabel = "Clear filters";
        stateAction = "clear-filters";
      } else {
        stateTitle = "The archive is empty";
        stateNote = "Stories appear here after the daily paper gathers coverage from your sources.";
      }
    } else if (!data.loaded && !data.loading && !data.error) {
      showState = true;
      stateBusy = true;
      stateTitle = view === "search" ? "Searching the archive" : "Loading the archive";
      stateNote = view === "search"
        ? "Looking for matching stories on this device."
        : "Gathering recently published stories from the local archive.";
    }

    renderState(showState, stateTitle, stateNote, stateLabel, stateError, stateBusy);

    const nodes = showState ? [] : items.map(buildCard);
    listNode.replaceChildren(...nodes);
    listNode.setAttribute("aria-busy", String(stateBusy));

    const more = $("more");
    if (!showState && data && data.hasMore) {
      more.hidden = false;
      more.disabled = data.loadingMore;
      more.textContent = data.loadingMore ? "Loading more…" : "More stories";
    } else {
      more.hidden = true;
      more.disabled = true;
    }

    let status = "";
    if (showState) {
      if (stateBusy) status = view === "search" ? "Searching…" : "Loading…";
    } else if (isSaved) {
      status = items.length + " saved";
    } else if (view === "search") {
      status = items.length + " " + (items.length === 1 ? "result" : "results")
        + (data.hasMore ? " shown" : "");
    } else {
      status = items.length + " " + (items.length === 1 ? "story" : "stories")
        + (data.hasMore ? " shown" : "");
    }
    $("list-status").textContent = status;

    if (focusInfo) {
      const card = cardFor(focusInfo.id);
      const target = card ? card.querySelector("." + focusInfo.cls) : null;
      if (target && !target.hidden) {
        target.focus({ preventScroll: true });
      } else {
        const first = listNode.querySelector(".card-select");
        (first || $("view-title")).focus({ preventScroll: true });
      }
    }
  }

  function renderDetail() {
    const story = selectedId ? findStory(selectedId) : null;
    const workspace = $("workspace");
    if (!story) {
      selectedId = "";
      workspace.dataset.selection = "none";
      $("detail-empty").hidden = false;
      $("detail-story").hidden = true;
      return;
    }
    workspace.dataset.selection = "story";
    $("detail-empty").hidden = true;
    $("detail-story").hidden = false;

    const topic = topicName(story);
    const topicNode = $("detail-topic");
    topicNode.textContent = topic;
    topicNode.hidden = !topic;
    $("detail-source").textContent = sourceName(story.source);
    setTime($("detail-time"), story.at);
    $("detail-heading").textContent = story.title;
    setSummary($("detail-summary"), story.summary);
    applyLink($("detail-link"), story);
    applyBookmark($("detail-save"), isSavedId(story.id), story.title);

    const read = $("detail-read");
    const opened = isOpenedId(story.id);
    read.textContent = opened ? "Mark unread" : "Mark read";
    read.disabled = !snapshot;
    read.setAttribute("aria-label",
      (opened ? "Mark unread: " : "Mark read: ") + truncate(story.title, 90));

    if (lastDetailId !== story.id) {
      $("detail-coverage").open = false;
      lastDetailId = story.id;
    }
    $("detail-coverage").hidden = !story.coverage.length;
    const rows = story.coverage.map((entry) => {
      const item = document.createElement("li");
      const link = document.createElement("a");
      link.href = entry.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = sourceName(entry.source) + " · " + entry.title;
      item.append(link);
      return item;
    });
    $("detail-coverage-list").replaceChildren(...rows);
  }

  function syncSelection() {
    for (const node of listNode.children) {
      const on = node.dataset.id === selectedId;
      node.classList.toggle("is-selected", on);
      const button = node.querySelector(".card-select");
      if (!button) continue;
      if (on) button.setAttribute("aria-current", "true");
      else button.removeAttribute("aria-current");
    }
    $("workspace").dataset.selection = selectedId ? "story" : "none";
  }

  function syncBookmarks() {
    if (!snapshot) return;
    const savedIds = new Set(snapshot.saved.map((story) => story.id));
    for (const node of listNode.children) {
      const button = node.querySelector(".bookmark");
      const story = findStory(node.dataset.id);
      if (button && story) applyBookmark(button, savedIds.has(story.id), story.title);
    }
    const selected = selectedId ? findStory(selectedId) : null;
    if (selected) applyBookmark($("detail-save"), savedIds.has(selected.id), selected.title);
    $("saved-count").textContent = snapshot.saved.length ? String(snapshot.saved.length) : "";
  }

  function syncReadState() {
    if (!snapshot) return;
    const opened = new Set(snapshot.opened);
    for (const node of listNode.children) {
      const on = opened.has(node.dataset.id);
      node.classList.toggle("is-read", on);
      const flag = node.querySelector(".card-flag");
      if (flag) flag.hidden = !on;
    }
    const story = selectedId ? findStory(selectedId) : null;
    if (!story) return;
    const read = $("detail-read");
    const on = opened.has(story.id);
    read.textContent = on ? "Mark unread" : "Mark read";
    read.disabled = !snapshot;
    read.setAttribute("aria-label",
      (on ? "Mark unread: " : "Mark read: ") + truncate(story.title, 90));
  }

  function render() {
    if (snapshot) {
      if (selectedId && !findStory(selectedId)) selectedId = "";
      if (!selectedId && wideQuery.matches) {
        const items = currentItems();
        if (items.length) selectedId = items[0].id;
      }
    } else {
      selectedId = "";
    }
    renderChrome();
    renderList();
    renderDetail();
    syncSelection();
  }

  function populateFilters() {
    if (!snapshot || filtersPopulated) return;
    const topicSelect = $("filter-topic");
    for (const [id, label] of Object.entries(snapshot.topics)) {
      topicSelect.add(new Option(label, id));
    }
    const merged = { ...snapshot.archivedSources };
    for (const [id, label] of Object.entries(snapshot.sources)) merged[id] = label;
    const sorted = Object.entries(merged)
      .sort((first, second) => first[1].localeCompare(second[1]) || first[0].localeCompare(second[0]));
    const sourceSelect = $("filter-source");
    for (const [id, label] of sorted) sourceSelect.add(new Option(label, id));
    filtersPopulated = true;
  }

  /* ---------- Loading ---------- */

  function handleIssueError(error) {
    issueError = describeError(error);
  }

  async function loadIssue() {
    if (loadingIssue) return;
    const seq = ++issueSeq;
    loadingIssue = true;
    issueError = "";
    render();
    try {
      const payload = await api("issue");
      if (seq !== issueSeq) return;
      snapshot = adoptSnapshot(payload);
      loadingIssue = false;
      populateFilters();
      if (view === "saved") {
        render();
      } else {
        const data = viewData[view];
        if (data.loaded && sameParams(data.params, readFilters())) render();
        else loadList(false);
      }
    } catch (error) {
      if (seq !== issueSeq) return;
      loadingIssue = false;
      focusFirstAfterLoad = false;
      handleIssueError(error);
      render();
    }
  }

  async function loadList(more = false) {
    if (!snapshot || view === "saved") return;
    const key = view;
    const data = viewData[key];
    if (more && (data.loading || data.loadingMore || !data.hasMore)) return;
    const params = more ? { ...data.params } : readFilters();
    const offset = more ? data.items.length : 0;
    const focusOnMore = more && document.activeElement === $("more");
    const seq = ++data.seq;
    if (more) {
      data.loadingMore = true;
    } else {
      data.loading = true;
      data.loadingMore = false;
      data.loaded = false;
      data.error = "";
      data.items = [];
      data.hasMore = false;
      data.params = params;
    }
    render();
    try {
      const page = await api("search", { ...params, offset });
      if (seq !== data.seq) return;
      const incoming = Array.isArray(page.results)
        ? page.results.map(normalizeStory).filter(Boolean) : [];
      data.items = more ? data.items.concat(incoming) : incoming;
      data.hasMore = page.hasMore === true;
      data.loaded = true;
      data.error = "";
      clearNotice();
    } catch (error) {
      if (seq !== data.seq) return;
      if (more) {
        setNotice(describeError(error), true);
      } else {
        data.items = [];
        data.hasMore = false;
        data.loaded = false;
        data.error = describeError(error);
      }
    } finally {
      if (seq === data.seq) {
        data.loading = false;
        data.loadingMore = false;
        if (view === key) {
          render();
          if (focusOnMore && data.loaded) {
            const moreButton = $("more");
            if (!moreButton.hidden) {
              moreButton.focus({ preventScroll: true });
            } else {
              const cards = listNode.children;
              const next = cards[Math.min(offset, cards.length - 1)];
              const target = next ? next.querySelector(".card-select") : null;
              (target || $("view-title")).focus();
            }
          }
          if (focusFirstAfterLoad) {
            focusFirstAfterLoad = false;
            if (data.loaded) {
              const first = listNode.querySelector(".card-select");
              (first || $("view-title")).focus();
            }
          }
        }
      }
    }
  }

  /* ---------- View, selection and actions ---------- */

  function setView(next, options = {}) {
    if (!snapshot || !VIEW_COPY[next]) return;
    const changed = view !== next;
    if (changed) {
      view = next;
      focusFirstAfterLoad = false;
      if (!wideQuery.matches) selectedId = "";
      clearNotice();
    }
    const data = next === "saved" ? null : viewData[next];
    const needsLoad = Boolean(data && (!data.loaded || !sameParams(data.params, readFilters())));
    if (needsLoad) loadList(false);
    else render();
    if (changed) window.scrollTo(0, 0);
    if (options.focusHeading) $("view-title").focus({ preventScroll: true });
  }

  function selectStory(id, options = {}) {
    if (id && !findStory(id)) return;
    selectedId = id;
    syncSelection();
    renderDetail();
    if (!id) return;
    if (options.focusCard) {
      const card = cardFor(id);
      const button = card ? card.querySelector(".card-select") : null;
      if (button) {
        button.focus({ preventScroll: true });
        card.scrollIntoView({ block: "nearest" });
      }
    }
    if (options.revealDetail && !wideQuery.matches) {
      $("detail").scrollIntoView({ block: "start" });
    }
    if (options.focusDetail && !wideQuery.matches) {
      $("detail-heading").focus({ preventScroll: true });
    }
  }

  function closeDetail() {
    const previous = selectedId;
    selectStory("");
    const card = previous ? cardFor(previous) : null;
    const target = card ? card.querySelector(".card-select") : null;
    (target || $("view-title")).focus();
  }

  function moveSelection(step) {
    const items = currentItems();
    if (!items.length) return;
    let index = items.findIndex((story) => story.id === selectedId);
    if (index < 0) index = step > 0 ? 0 : items.length - 1;
    else index = Math.min(items.length - 1, Math.max(0, index + step));
    selectStory(items[index].id, { focusCard: true });
  }

  function resetFilters() {
    $("query").value = "";
    $("filter-topic").value = "";
    $("filter-source").value = "";
    $("filter-days").value = "0";
    $("clear-filters").hidden = true;
  }

  function clearFilters() {
    resetFilters();
    if (snapshot && view !== "saved") {
      focusFirstAfterLoad = true;
      loadList(false);
    }
  }

  async function toggleBookmark(id) {
    if (!snapshot || actionBusy || !id) return;
    const story = findStory(id) || snapshot.saved.find((entry) => entry.id === id);
    if (!story) return;
    const saved = isSavedId(id);
    const active = document.activeElement;
    const focusCardNode = active instanceof Element ? active.closest(".card") : null;
    const focusId = focusCardNode && listNode.contains(focusCardNode) ? focusCardNode.dataset.id : "";
    const focusClass = focusId && active.classList.contains("bookmark") ? "bookmark" : "";
    actionBusy = true;
    syncBookmarks();
    renderDetail();
    try {
      const payload = await api("action", { action: saved ? "unsave" : "save", id });
      snapshot = adoptSnapshot(payload);
      actionBusy = false;
      if (view === "saved") {
        render();
        if (focusId) {
          const card = cardFor(focusId);
          const target = card && focusClass ? card.querySelector("." + focusClass) : null;
          if (target) target.focus({ preventScroll: true });
          else {
            const first = listNode.querySelector(".card-select");
            (first || $("view-title")).focus({ preventScroll: true });
          }
        }
      } else {
        syncBookmarks();
        renderDetail();
      }
      setNotice(saved ? "Removed from Saved." : "Saved for later.");
    } catch (error) {
      actionBusy = false;
      syncBookmarks();
      renderDetail();
      setNotice(describeError(error), true);
    }
  }

  async function setRead(id, read, quiet = false) {
    if (!snapshot || actionBusy || !id) return;
    if (isOpenedId(id) === read) return;
    if (!findStory(id) && !snapshot.saved.some((entry) => entry.id === id)) return;
    actionBusy = true;
    syncBookmarks();
    renderDetail();
    try {
      const payload = await api("action", { action: read ? "read" : "unread", id });
      snapshot = adoptSnapshot(payload);
      actionBusy = false;
      syncReadState();
      syncBookmarks();
      renderDetail();
      if (!quiet) setNotice(read ? "Marked as read." : "Marked as unread.");
    } catch (error) {
      actionBusy = false;
      syncReadState();
      syncBookmarks();
      renderDetail();
      if (!quiet) setNotice(describeError(error), true);
    }
  }

  function handleStateAction() {
    if (stateAction === "retry-issue") {
      focusFirstAfterLoad = true;
      loadIssue();
    } else if (stateAction === "retry-view") {
      focusFirstAfterLoad = true;
      loadList(false);
    } else if (stateAction === "clear-filters") {
      clearFilters();
    } else if (stateAction === "browse-archive") {
      setView("archive", { focusHeading: true });
    }
  }

  /* ---------- Events ---------- */

  for (const [name, button] of Object.entries(tabs)) {
    button.addEventListener("click", () => setView(name));
  }

  $("filters").addEventListener("submit", (event) => {
    event.preventDefault();
    if (!snapshot || view === "saved") return;
    focusFirstAfterLoad = false;
    loadList(false);
  });

  for (const id of ["filter-topic", "filter-source", "filter-days"]) {
    $(id).addEventListener("change", () => {
      if (!snapshot || view === "saved") return;
      focusFirstAfterLoad = false;
      loadList(false);
    });
  }

  $("query").addEventListener("input", () => {
    $("clear-filters").hidden = !snapshot || view === "saved" || !filtersActive();
  });
  $("clear-filters").addEventListener("click", clearFilters);
  $("more").addEventListener("click", () => loadList(true));
  $("detail-close").addEventListener("click", closeDetail);
  $("detail-save").addEventListener("click", () => {
    if (selectedId) toggleBookmark(selectedId);
  });
  $("detail-read").addEventListener("click", () => {
    if (selectedId) setRead(selectedId, !isOpenedId(selectedId));
  });
  $("detail-link").addEventListener("click", () => {
    if (selectedId) setRead(selectedId, true, true);
  });
  $("state-action").addEventListener("click", handleStateAction);

  listNode.addEventListener("click", (event) => {
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    const select = target.closest(".card-select");
    if (select) {
      const card = select.closest(".card");
      if (card) selectStory(card.dataset.id, { revealDetail: true, focusDetail: event.detail === 0 });
      return;
    }
    const bookmark = target.closest(".bookmark");
    if (bookmark) {
      const card = bookmark.closest(".card");
      if (card) toggleBookmark(card.dataset.id);
      return;
    }
    const link = target.closest(".card-link");
    if (link) {
      const card = link.closest(".card");
      if (card) setRead(card.dataset.id, true, true);
    }
  });

  listNode.addEventListener("auxclick", (event) => {
    if (event.button !== 1) return;
    const link = event.target instanceof Element ? event.target.closest(".card-link") : null;
    const card = link ? link.closest(".card") : null;
    if (card) setRead(card.dataset.id, true, true);
  });

  document.addEventListener("keydown", (event) => {
    if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
    const target = event.target;
    if (target instanceof Element
        && target.closest("input, textarea, select, [contenteditable='true']")) return;
    if (!snapshot) return;
    const key = event.key;
    if (key === "1" || key === "2" || key === "3") {
      event.preventDefault();
      if (key === "1") setView("archive", { focusHeading: true });
      else if (key === "2") setView("saved", { focusHeading: true });
      else {
        setView("search");
        $("query").focus();
      }
      return;
    }
    if (key === "/") {
      event.preventDefault();
      if (view !== "search") setView("search");
      $("query").focus();
      return;
    }
    if (key === "j" || key === "J") {
      event.preventDefault();
      moveSelection(1);
      return;
    }
    if (key === "k" || key === "K") {
      event.preventDefault();
      moveSelection(-1);
      return;
    }
    if (key === "s" || key === "S") {
      if (!selectedId) return;
      event.preventDefault();
      toggleBookmark(selectedId);
      return;
    }
    if (key === "Escape" && !wideQuery.matches && selectedId) {
      event.preventDefault();
      closeDetail();
    }
  });

  function syncLayout() {
    $("detail").tabIndex = wideQuery.matches ? 0 : -1;
  }

  const onWideChange = () => {
    syncLayout();
    if (!snapshot) return;
    if (!wideQuery.matches) selectedId = "";
    render();
  };
  if (typeof wideQuery.addEventListener === "function") wideQuery.addEventListener("change", onWideChange);
  else if (typeof wideQuery.addListener === "function") wideQuery.addListener(onWideChange);

  syncLayout();
  loadIssue();
})();
