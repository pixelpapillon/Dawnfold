function wireReadingModel({api, describeError, getProfile, setProfile}) {
  const el = (id) => document.getElementById(id);
  const settings = el("reading-model-dialog");
  const provider = el("reading-provider");
  const model = el("reading-model-id");
  const language = el("reading-model-language");
  const key = el("reading-model-key");
  const remember = el("reading-remember-key");
  const forget = el("reading-forget-key");
  const test = el("test-reading-model");
  const save = el("save-reading-model");
  const modelStatus = el("reading-model-status");
  const labels = {off: "Off", ollama: "Ollama", openai: "OpenAI", deepseek: "DeepSeek", anthropic: "Anthropic"};
  const keyNames = {openai: "DAWNFOLD_OPENAI_API_KEY", deepseek: "DAWNFOLD_DEEPSEEK_API_KEY", anthropic: "DAWNFOLD_ANTHROPIC_API_KEY"};
  let original = null, credential = "none", settingsTicket = 0, pendingModelOperation = "", keychainAvailable = false;

  function status(node, message) {
    node.hidden = !message;
    node.textContent = message;
  }

  function refreshSettingsForm() {
    const name = provider.value;
    const enabled = name !== "off";
    const cloud = Object.hasOwn(keyNames, name);
    const sessionKey = original?.provider === name && ["session", "keychain"].includes(credential);
    el("reading-model-field").hidden = !enabled;
    el("reading-language-field").hidden = !enabled;
    el("reading-key-field").hidden = !cloud;
    el("reading-key-note").hidden = !cloud;
    el("reading-forget-field").hidden = !sessionKey;
    el("reading-remember-field").hidden = !cloud || !keychainAvailable;
    remember.disabled = !key.value.trim() || forget.checked || Boolean(pendingModelOperation);
    for (const control of [provider, model, language, key, forget]) {
      control.disabled = !original || Boolean(pendingModelOperation);
    }
    key.disabled ||= forget.checked;
    test.disabled = !original || !enabled || Boolean(pendingModelOperation) || forget.checked;
    save.disabled = !original || Boolean(pendingModelOperation);
    el("close-reading-model").disabled = pendingModelOperation === "save";
    model.placeholder = name === "deepseek" ? "deepseek-flash or deepseek-v4-pro" : "";
    el("reading-provider-note").textContent = name === "off"
      ? "Your daily edition and reading feedback work with the model off."
      : cloud
        ? `Review sends only the excerpts you confirm to ${labels[name]}. The connection test uses sample text.`
        : "Use a downloaded Ollama model. Disable cloud features in Ollama for local-only inference.";
    const currentKey = sessionKey ? (credential === "keychain" ? "A Keychain key is available." : "A session key is available.") :
      original?.provider === name && credential === "environment" ? "Dawnfold found an environment key." : "";
    el("reading-key-note").textContent = cloud
      ? [currentKey, `A key lasts for this session unless you save it in Keychain.`].filter(Boolean).join(" ")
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
    remember.checked = false;
    refreshSettingsForm();
    status(modelStatus, "Loading model settings…");
    settings.showModal();
    try {
      const result = await api("model");
      if (!settings.open || settingsTicket !== ticket) return;
      original = profileFields(result);
      credential = result.credential;
      keychainAvailable = result.keychainAvailable === true;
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
      if (operation === "save" && keychainAvailable && remember.checked) payload.rememberKey = true;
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
    remember.checked = false;
    model.value = provider.value === original?.provider ? original.model
      : provider.value === "deepseek" ? "deepseek-flash" : "";
    status(modelStatus, "");
    refreshSettingsForm();
  });
  key.addEventListener("input", refreshSettingsForm);
  forget.addEventListener("change", () => {
    if (forget.checked) key.value = "";
    refreshSettingsForm();
  });
  test.addEventListener("click", () => applySettings("test"));
  el("reading-model-form").addEventListener("submit", (event) => {
    event.preventDefault();
    applySettings("save");
  });
  return {showSettingSummary};
}
