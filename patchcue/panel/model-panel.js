function wireReadingModel({api, describeError, getProfile, setProfile}) {
  const el = (id) => document.getElementById(id);
  const settings = el("reading-model-dialog");
  const brief = el("story-brief-dialog");
  const provider = el("reading-provider");
  const model = el("reading-model-id");
  const language = el("reading-model-language");
  const key = el("reading-model-key");
  const forget = el("reading-forget-key");
  const test = el("test-reading-model");
  const save = el("save-reading-model");
  const generate = el("generate-story-brief");
  const modelStatus = el("reading-model-status");
  const briefStatus = el("story-brief-status");
  const labels = {off: "Off", ollama: "Ollama", openai: "OpenAI", anthropic: "Anthropic"};
  const keyNames = {openai: "DAWNFOLD_OPENAI_API_KEY", anthropic: "DAWNFOLD_ANTHROPIC_API_KEY"};
  let original = null, credential = "none", settingsTicket = 0, pendingModelOperation = "";
  let storyDraft = null, briefTicket = 0, briefBusy = false;

  function status(node, message) {
    node.hidden = !message;
    node.textContent = message;
  }

  function refreshSettingsForm() {
    const name = provider.value;
    const enabled = name !== "off";
    const cloud = Object.hasOwn(keyNames, name);
    const sessionKey = original?.provider === name && credential === "session";
    el("reading-model-field").hidden = !enabled;
    el("reading-language-field").hidden = !enabled;
    el("reading-key-field").hidden = !cloud;
    el("reading-key-note").hidden = !cloud;
    el("reading-forget-field").hidden = !sessionKey;
    for (const control of [provider, model, language, key, forget]) {
      control.disabled = !original || Boolean(pendingModelOperation);
    }
    key.disabled ||= forget.checked;
    test.disabled = !original || !enabled || Boolean(pendingModelOperation) || forget.checked;
    save.disabled = !original || Boolean(pendingModelOperation);
    el("close-reading-model").disabled = pendingModelOperation === "save";
    el("reading-provider-note").textContent = name === "off"
      ? "Your daily edition and reading feedback work with the model off."
      : cloud
        ? `Briefs send the selected headline and publisher summary to ${labels[name]}. The test uses sample text.`
        : "Use a downloaded Ollama model. Disable cloud features in Ollama for local-only inference.";
    const currentKey = sessionKey ? "A session key is available." :
      original?.provider === name && credential === "environment" ? "Dawnfold found an environment key." : "";
    el("reading-key-note").textContent = cloud
      ? [currentKey, `Pasted keys clear when the service quits. You can also set ${keyNames[name]}.`].filter(Boolean).join(" ")
      : "";
  }

  function profileFields(values) {
    return {provider: values.provider, model: values.model, language: values.language};
  }

  function showSettingSummary() {
    const profile = getProfile();
    el("reading-model-settings").hidden = !profile;
    el("reading-model-current").textContent = !profile ? "" : profile.provider === "off"
      ? "Off · Standard edition"
      : `${labels[profile.provider]} · ${profile.model}`;
  }

  async function openSettings() {
    const ticket = ++settingsTicket;
    original = null;
    pendingModelOperation = "";
    provider.value = "off";
    key.value = "";
    forget.checked = false;
    refreshSettingsForm();
    status(modelStatus, "Loading model settings…");
    settings.showModal();
    try {
      const result = await api("model");
      if (!settings.open || settingsTicket !== ticket) return;
      original = profileFields(result);
      credential = result.credential;
      provider.value = result.provider;
      model.value = result.model;
      language.value = result.language;
      status(modelStatus, "");
      refreshSettingsForm();
      provider.focus();
    } catch (error) {
      if (settings.open && settingsTicket === ticket) status(modelStatus, describeError(error));
    }
  }

  async function applySettings(operation) {
    if (!original || pendingModelOperation || !settings.open) return;
    const ticket = settingsTicket;
    const name = provider.value;
    const profile = {provider: name, model: model.value.trim(), language: language.value};
    if (name !== "off" && !profile.model) {
      status(modelStatus, "Enter the exact model ID shown by your provider.");
      model.focus();
      return;
    }
    const payload = {operation, profile, previous: original, forgetKey: forget.checked};
    if (Object.hasOwn(keyNames, name) && key.value.trim() && !forget.checked) {
      payload.key = key.value.trim();
    }
    pendingModelOperation = operation;
    refreshSettingsForm();
    status(modelStatus, operation === "test" ? "Testing with sample text…" : "Saving model settings…");
    try {
      const result = await api("model", payload, 60000);
      if (!settings.open || settingsTicket !== ticket) return;
      if (operation === "test") status(modelStatus, "The selected model responded. Save to use it.");
      else {
        key.value = "";
        setProfile(profileFields(result));
        showSettingSummary();
        settings.close();
      }
    } catch (error) {
      if (settings.open && settingsTicket === ticket) status(modelStatus, describeError(error));
    } finally {
      if (settingsTicket === ticket) {
        pendingModelOperation = "";
        refreshSettingsForm();
      }
    }
  }

  function showStoryAction(story) {
    const profile = getProfile();
    const available = profile && profile.provider !== "off" && story?.summary?.trim();
    el("open-story-brief").hidden = !available;
    storyDraft = available ? {story, profile} : null;
  }

  function openBrief() {
    if (!storyDraft) return;
    const {story, profile} = storyDraft;
    const cloud = Object.hasOwn(keyNames, profile.provider);
    el("story-brief-title").textContent = story.title;
    el("story-brief-scope").textContent = cloud
      ? `Send this headline and its publisher summary to ${labels[profile.provider]} for a short reading brief.`
      : "Use Ollama to explain this story from its headline and publisher summary.";
    generate.textContent = cloud ? `Send to ${labels[profile.provider]}` : "Generate brief";
    generate.disabled = false;
    el("story-brief-result").hidden = true;
    status(briefStatus, "");
    brief.showModal();
  }

  async function generateBrief() {
    if (!storyDraft || briefBusy) return;
    const ticket = ++briefTicket;
    const {story, profile} = storyDraft;
    briefBusy = true;
    generate.disabled = true;
    el("story-brief-result").hidden = true;
    status(briefStatus, "Writing a reading brief…");
    try {
      const result = await api("story-brief", {
        id: story.id, profile, allowCloud: Object.hasOwn(keyNames, profile.provider),
      }, 60000);
      if (!brief.open || briefTicket !== ticket) return;
      el("story-brief-text").textContent = result.brief;
      el("story-brief-provider").textContent = `${labels[result.provider]} · ${result.model}`;
      el("story-brief-result").hidden = false;
      generate.hidden = true;
      status(briefStatus, "Reading brief ready.");
    } catch (error) {
      if (brief.open && briefTicket === ticket) status(briefStatus, describeError(error));
    } finally {
      if (briefTicket === ticket) {
        briefBusy = false;
        generate.disabled = false;
      }
    }
  }

  el("open-reading-model").addEventListener("click", openSettings);
  el("close-reading-model").addEventListener("click", () => settings.close());
  settings.addEventListener("cancel", (event) => {
    if (pendingModelOperation === "save") event.preventDefault();
  });
  settings.addEventListener("close", () => {
    if (!settings.open) key.value = "";
  });
  provider.addEventListener("change", () => {
    key.value = "";
    forget.checked = false;
    model.value = provider.value === original?.provider ? original.model : "";
    status(modelStatus, "");
    refreshSettingsForm();
  });
  forget.addEventListener("change", () => {
    if (forget.checked) key.value = "";
    refreshSettingsForm();
  });
  test.addEventListener("click", () => applySettings("test"));
  el("reading-model-form").addEventListener("submit", (event) => {
    event.preventDefault();
    applySettings("save");
  });
  el("open-story-brief").addEventListener("click", openBrief);
  el("close-story-brief").addEventListener("click", () => brief.close());
  generate.addEventListener("click", generateBrief);
  brief.addEventListener("close", () => {
    if (brief.open) return;
    briefTicket += 1;
    briefBusy = false;
    generate.hidden = false;
    el("story-brief-text").textContent = "";
  });
  return {showSettingSummary, showStoryAction};
}
