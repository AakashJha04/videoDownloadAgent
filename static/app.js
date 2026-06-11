const form = document.querySelector("#downloadForm");
const urlsInput = document.querySelector("#urls");
const outputDirInput = document.querySelector("#outputDir");
const saveTheVideoFallbackInput = document.querySelector("#saveTheVideoFallback");
const startButton = document.querySelector("#startButton");
const clearButton = document.querySelector("#clearButton");
const dependencyStatus = document.querySelector("#dependencyStatus");
const jobTitle = document.querySelector("#jobTitle");
const jobState = document.querySelector("#jobState");
const emptyState = document.querySelector("#emptyState");
const jobList = document.querySelector("#jobList");

let activeJobId = null;
let pollTimer = null;

function statusLabel(status) {
  const labels = {
    pending: "Pending",
    running: "Running",
    partial: "Partial",
    done: "Done",
    error: "Error",
  };
  return labels[status] || status;
}

function setJobState(status) {
  jobState.textContent = statusLabel(status);
  jobState.className = `status-pill ${["done", "partial", "error"].includes(status) ? status : "muted"}`;
}

function renderJob(job) {
  emptyState.style.display = "none";
  jobTitle.textContent = `${job.items.length} URL${job.items.length === 1 ? "" : "s"}`;
  setJobState(job.status);

  jobList.innerHTML = job.items
    .map((item) => {
      const progress = Math.round(item.progress || 0);
      const filename = item.filename
        ? `<div class="filename">Saved: ${escapeHtml(item.filename)}</div>`
        : "";
      const error = item.error
        ? `<div class="error">${escapeHtml(item.error)}</div>`
        : "";

      return `
        <article class="job-item ${escapeHtml(item.status)}">
          <div class="job-topline">
            <div class="url">${escapeHtml(item.url)}</div>
            <span class="status-pill">${statusLabel(item.status)}</span>
          </div>
          <div class="message">${escapeHtml(item.message || "")}</div>
          ${filename}
          ${error}
          <div class="progress-track" aria-label="Download progress">
            <div class="progress-bar" style="width: ${progress}%"></div>
          </div>
        </article>
      `;
    })
    .join("");

  if (["done", "partial", "error"].includes(job.status)) {
    stopPolling();
    startButton.disabled = false;
  }
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

async function pollJob() {
  if (!activeJobId) return;
  const response = await fetch(`/api/jobs/${activeJobId}`);
  if (!response.ok) return;
  const job = await response.json();
  renderJob(job);
}

async function loadHealth() {
  const response = await fetch("/api/health");
  const health = await response.json();
  outputDirInput.value = health.defaultDownloadDir;

  if (health.ytDlpInstalled) {
    dependencyStatus.textContent = "yt-dlp ready";
    dependencyStatus.classList.remove("error");
  } else {
    dependencyStatus.textContent = "Install required";
    dependencyStatus.classList.add("error");
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  startButton.disabled = true;
  stopPolling();

  const response = await fetch("/api/jobs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      urls: urlsInput.value,
      outputDir: outputDirInput.value,
      useSaveTheVideoFallback: saveTheVideoFallbackInput.checked,
    }),
  });

  if (!response.ok) {
    const message = await response.text();
    alert(message || "Could not start downloads");
    startButton.disabled = false;
    return;
  }

  const job = await response.json();
  activeJobId = job.id;
  renderJob(job);
  pollTimer = setInterval(pollJob, 1000);
  await pollJob();
});

clearButton.addEventListener("click", () => {
  urlsInput.value = "";
  activeJobId = null;
  stopPolling();
  jobList.innerHTML = "";
  emptyState.style.display = "grid";
  jobTitle.textContent = "No active job";
  setJobState("idle");
  startButton.disabled = false;
});

loadHealth().catch(() => {
  dependencyStatus.textContent = "Server unavailable";
  dependencyStatus.classList.add("error");
});
