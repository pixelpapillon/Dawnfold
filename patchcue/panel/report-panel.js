function wireReportComparison({api, describeError, storyLink, sourceName}) {
  const el = (id) => document.getElementById(id);
  const dialog = el("evidence-dialog");
  const local = el("evidence-local");
  const review = el("evidence-review");
  const status = el("evidence-status");
  const error = el("evidence-error");
  const prepare = el("prepare-evidence");
  const send = el("run-evidence");
  const cancel = el("cancel-evidence");
  const footer = el("evidence-footer");
  const labels = {ollama: "Ollama", deepseek: "DeepSeek", openai: "OpenAI", anthropic: "Anthropic"};
  const dateFormat = new Intl.DateTimeFormat(undefined, {month: "short", day: "numeric"});
  let request = null;

  function node(tag, text, classes) {
    const element = document.createElement(tag);
    element.textContent = text || "";
    if (classes) element.className = classes;
    return element;
  }

  function report(story, label, changes) {
    if (!story) return null;
    const article = node("article", "", "report-article");
    const date = story.day ? new Date(story.day + "T12:00:00") : new Date(story.at * 1000);
    const meta = [sourceName(story.source), Number.isFinite(date.valueOf()) ? dateFormat.format(date) : ""];
    const heading = node("h3", label, "report-stage");
    const excerpt = node("blockquote", story.summary || "This report has no publisher excerpt.");
    const summary = story.summary || "";
    const spans = [];
    const blocks = new Set(changes.filter(Boolean));
    for (const block of blocks) {
      // Locate whole sentences within the publisher text, keeping their original spacing.
      const start = summary.indexOf(block);
      if (start !== -1) spans.push({start, end: start + block.length});
    }
    if (spans.length) {
      const segments = [];
      let position = 0;
      for (const {start, end} of spans.sort((a, b) => a.start - b.start || b.end - a.end)) {
        if (start < position) continue;
        segments.push(summary.slice(position, start), node("mark", summary.slice(start, end)));
        position = end;
      }
      excerpt.replaceChildren(...segments, summary.slice(position));
    }
    article.append(heading, storyLink(story), node("p", meta.filter(Boolean).join(" · "), "report-meta"), excerpt);
    if (story.summaryTruncated) article.append(node("p", "Excerpt ends before the full report.", "report-meta"));
    return article;
  }

  function controls(mode) {
    const reviewing = mode === "confirm" || mode === "sending";
    local.hidden = status.hidden = reviewing;
    prepare.hidden = mode !== "available";
    send.hidden = mode !== "confirm";
    cancel.hidden = !reviewing;
    footer.hidden = prepare.hidden && send.hidden && cancel.hidden;
  }

  function showReview(title, note, rows) {
    const heading = el("report-review-title");
    heading.textContent = title;
    el("report-review-note").textContent = note;
    el("evidence-preview-list").replaceChildren(...rows.map(({label, text, report}) => {
      const row = node("li");
      row.append(node("div", label, "report-stage"), node("p", text));
      if (report?.url) {
        const observed = report.day ? new Date(report.day + "T12:00:00") : null;
        const attribution = [report.source && sourceName(report.source),
          Number.isFinite(observed?.getTime()) && dateFormat.format(observed)].filter(Boolean).join(" · ");
        if (attribution) row.append(node("p", attribution, "report-meta"));
        const link = storyLink(report);
        if (link.hasAttribute("href")) {
          link.textContent = "Open original ↗";
          link.setAttribute("aria-label", "Open original · " + report.title);
          row.append(link);
        }
      }
      return row;
    }));
    review.hidden = false;
    review.parentElement.scrollTop = 0;
    heading.focus({preventScroll: true});
  }

  function showError(failure) {
    error.textContent = describeError(failure);
    error.hidden = false;
  }

  function invalidate(current) {
    if (current?.token) {
      void api("evidence-cancel", {previewId: current.token}).catch(() => {});
      current.token = null;
    }
  }

  async function open(story, day) {
    invalidate(request);
    const current = {input: day ? {id: story.id, day} : {id: story.id}, mode: "loading", token: null};
    request = current;
    local.replaceChildren();
    review.hidden = error.hidden = true;
    status.textContent = "Finding earlier coverage…";
    prepare.disabled = false;
    controls("loading");
    if (!dialog.open) dialog.showModal();
    try {
      const comparison = await api("story-evidence", current.input);
      if (request !== current || !dialog.open) return;
      const before = comparison.before;
      const after = comparison.after;
      const sameReport = before?.id === after?.id && before?.source === after?.source;
      status.textContent = comparison.status === "updated"
        ? (sameReport ? "The publisher’s wording changed." : "The available reports differ.")
        : comparison.status === "duplicate" ? "The available excerpts match."
        : comparison.reason || "There is no earlier report to compare.";
      const changes = comparison.changes || [];
      const reports = [
        report(before, "Earlier report", changes.map(change => change.before)),
        report(after, "Current report", changes.map(change => change.after)),
      ].filter(Boolean);
      local.replaceChildren(...reports);
      current.mode = comparison.modelAvailable ? "available" : "local";
      controls(current.mode);
    } catch (failure) {
      if (request !== current || !dialog.open) return;
      status.textContent = "Comparison unavailable";
      showError(failure);
    }
  }

  prepare.addEventListener("click", async () => {
    const current = request;
    if (current?.mode !== "available") return;
    current.mode = "preparing";
    prepare.disabled = true;
    error.hidden = true;
    try {
      const draft = await api("evidence-preview", current.input);
      if (request !== current || !dialog.open || current.mode !== "preparing") {
        invalidate({token: draft.previewId});
        return;
      }
      current.token = draft.previewId;
      current.reports = draft.reports;
      current.mode = "confirm";
      const provider = labels[draft.provider] || draft.provider;
      send.textContent = "Send to " + provider;
      controls("confirm");
      showReview(
        "Review excerpts before sending",
        provider + " · " + draft.model,
        draft.excerpts.map((row) => ({label: row.title, text: row.excerpt})),
      );
    } catch (failure) {
      if (request !== current || !dialog.open) return;
      current.mode = "available";
      showError(failure);
    } finally {
      if (request === current) prepare.disabled = false;
    }
  });

  send.addEventListener("click", async () => {
    const current = request;
    if (!current?.token || current.mode !== "confirm") return;
    const token = current.token;
    current.mode = "sending";
    controls("sending");
    const heading = el("report-review-title");
    heading.textContent = "Reviewing excerpts…";
    heading.focus({preventScroll: true});
    try {
      const result = await api("evidence-run", {previewId: token}, 30000);
      if (request !== current || !dialog.open || current.token !== token) return;
      showReview("Evidence selected by the model", "Read each excerpt in its original context.",
        [...result.before.map((row) => ({label: "Earlier excerpt", text: row.text, report: current.reports?.before})),
         ...result.after.map((row) => ({label: "Current excerpt", text: row.text, report: current.reports?.after}))]);
      current.mode = "done";
      current.token = null;
      controls(current.mode);
    } catch (failure) {
      if (request !== current || !dialog.open || current.token !== token) return;
      review.hidden = true;
      current.mode = "available";
      controls(current.mode);
      showError(failure);
    } finally {
      if (request === current && current.token === token) invalidate(current);
    }
  });

  cancel.addEventListener("click", () => {
    invalidate(request);
    if (!request) return;
    request.mode = "available";
    review.hidden = error.hidden = true;
    controls("available");
    prepare.focus();
  });
  el("close-evidence").addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => {
    if (dialog.open) return;
    invalidate(request);
    request = null;
    local.replaceChildren();
    el("evidence-preview-list").replaceChildren();
  });
  return {open};
}
