const byId = id => document.getElementById(id);
const statusText = text => {byId("status").textContent = text;};
function openJob(id) {
  byId("fill").elements.id.value = id;
  byId("open").href = "http://127.0.0.1:8765/jobs/" + id;
  byId("open").textContent = "Open job #" + id + " ↗";
}

byId("pair").onsubmit = async event => {
  event.preventDefault();
  await chrome.storage.session.set({token: event.target.elements.token.value.trim()});
  event.target.reset();
  byId("connect").open = false;
  statusText("Token saved for this browser session. It will be checked on first use.");
};
byId("forget").onclick = async () => {
  await chrome.storage.session.clear();
  statusText("Connection cleared.");
};

async function start() {
  const [tab] = await chrome.tabs.query({active: true, lastFocusedWindow: true});
  const key = "tab-" + tab.id;
  const session = await chrome.storage.session.get(["token", key]);
  byId("connect").open = !session.token;
  if (!tab.url?.startsWith("https://")) {
    byId("capture").hidden = byId("company").hidden = true;
    statusText("Open a job on an HTTPS page.");
    return;
  }
  const host = new URL(tab.url).hostname;
  byId("host").textContent = host;
  if (/(^|\.)(linkedin|naukri|lnkd|naukriindia)\./i.test(host)) {
    byId("company").hidden = true;
    statusText("Manual only. Paste details here, then complete and submit on the site.");
  }
  if (session[key]) openJob(session[key]);
  byId("capture").elements.title.value = (tab.title || "").slice(0, 240);
  async function send(event) {
    event.preventDefault();
    const form = event.target;
    const button = form.querySelector("button");
    button.disabled = true;
    try {
      const payload = form.id === "capture"
        ? {action: "save", job: Object.fromEntries(new FormData(form))}
        : {action: "fill", id: Number(form.elements.id.value)};
      const result = await chrome.runtime.sendMessage({...payload, tab: tab.id, url: tab.url});
      statusText(result.text);
      if (result.id) openJob(result.id);
    } catch {
      statusText("Cannot reach the companion. Check Jobpilot and reload the extension.");
    } finally {
      button.disabled = false;
    }
  }
  byId("capture").onsubmit = byId("fill").onsubmit = send;
}
start();
