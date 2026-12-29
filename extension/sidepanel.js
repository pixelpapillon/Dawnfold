const base = "http://127.0.0.1:8765/";
const retry = document.getElementById("retry");
async function connect() {
  retry.disabled = true;
  const output = document.getElementById("status");
  output.textContent = "Connecting to Dawnfold on this device…";
  try {
    const response = await fetch(base + "api/issue", { signal: AbortSignal.timeout(3500) });
    if (!response.ok) throw new Error("Service unavailable");
    const feed = document.getElementById("receipt");
    feed.src = base;
    feed.hidden = false;
    document.getElementById("connection").hidden = true;
  } catch {
    output.textContent = "Start Dawnfold from the project folder, then reconnect.";
    document.getElementById("command").hidden = false;
    retry.hidden = false;
    retry.disabled = false;
  }
}
retry.addEventListener("click", connect);
connect();
