importScripts("content.js");
const local = "http://127.0.0.1:8765";
const social = /(^|\.)(linkedin|naukri|lnkd|naukriindia)\./i;

async function request(path, job) {
  const {token} = await chrome.storage.session.get("token");
  if (!token) throw new Error("Connect with your Jobpilot token first.");
  const response = await fetch(local + "/api/extension/jobs" + path, {
    method: job ? "POST" : "GET",
    body: job ? JSON.stringify(job) : undefined,
    headers: {"Content-Type": "application/json", Authorization: "Bearer " + token},
    redirect: "error", cache: "no-store", credentials: "omit", signal: AbortSignal.timeout(10000)
  });
  if (response.status === 401) throw new Error("Check the token and reconnect.");
  if (response.status === 403) throw new Error("No eligible company form. Check the job in Jobpilot.");
  if (!response.ok) throw new Error("Check the job details or ID and try again.");
  return response.json();
}

async function handle(message) {
  const [tab] = await chrome.tabs.query({active: true, lastFocusedWindow: true});
  if (!tab?.url?.startsWith("https://") || tab.url !== message.url || tab.id !== message.tab) {
    throw new Error("Reopen Jobpilot on your HTTPS job page.");
  }
  const url = new URL(tab.url);
  if (url.username || url.password) throw new Error("Remove credentials from the URL.");
  if (message.action === "save") {
    const result = await request("", {...message.job, source: "manual", url: tab.url});
    if (!Number.isSafeInteger(result.id)) throw new Error("No job returned.");
    const key = "tab-" + tab.id;
    await chrome.storage.session.set({[key]: result.id});
    const status = result.duplicate ? "Already saved" : "Saved";
    return {id: result.id, text: status + " as job #" + result.id + ". Open Jobpilot to review."};
  }
  if (message.action !== "fill" || social.test(url.hostname) ||
      !Number.isSafeInteger(message.id) || message.id <= 0) {
    throw new Error("Only mapped company jobs can be filled.");
  }
  const packet = await request("/" + message.id + "/packet");
  if (packet.url !== tab.url) throw new Error("Open the exact job link from Jobpilot.");
  const [injection] = await chrome.scripting.executeScript({
    target: {tabId: tab.id}, func: fillCompany, args: [packet], world: "ISOLATED"
  });
  return {text: injection.result || "Check the form manually."};
}

chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (sender.id !== chrome.runtime.id || sender.url !== chrome.runtime.getURL("popup.html")) return;
  handle(message).then(reply).catch(error => {
    reply({text: error instanceof TypeError ? "Start Jobpilot locally on port 8765." : error.message});
  });
  return true;
});
