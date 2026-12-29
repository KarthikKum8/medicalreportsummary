const dropzone = document.getElementById("dropzone");
const fileInput = document.getElementById("fileInput");
const filePreview = document.getElementById("filePreview");
const fileList = document.getElementById("fileList");
const generateBtn = document.getElementById("generateBtn");
const statusEl = document.getElementById("status");
const resultsPanel = document.getElementById("resultsPanel");

let selectedFiles = [];

dropzone.addEventListener("click", () => fileInput.click());
dropzone.addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === " ") { e.preventDefault(); fileInput.click(); }
});
dropzone.addEventListener("dragover", (e) => { e.preventDefault(); dropzone.classList.add("dragover"); });
dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
dropzone.addEventListener("drop", (e) => {
  e.preventDefault();
  dropzone.classList.remove("dragover");
  setFiles(e.dataTransfer.files);
});
fileInput.addEventListener("change", () => setFiles(fileInput.files));

function setFiles(fileListInput) {
  const all = Array.from(fileListInput);
  selectedFiles = all.filter((f) => f.name.toLowerCase().endsWith(".docx"));
  const skippedCount = all.length - selectedFiles.length;

  fileList.innerHTML = selectedFiles.map((f) => `<li>${escapeHtml(f.name)} (${formatSize(f.size)})</li>`).join("");
  filePreview.querySelector("h3").textContent =
    `${selectedFiles.length} file(s) selected` + (skippedCount ? `, ${skippedCount} skipped (not .docx)` : "");
  filePreview.hidden = selectedFiles.length === 0;
  generateBtn.disabled = selectedFiles.length === 0;

  setStatus(selectedFiles.length ? `Ready — ${selectedFiles.length} file(s) selected.` : "");
}

function formatSize(bytes) {
  return bytes < 1024 * 1024 ? `${Math.round(bytes / 1024)} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

generateBtn.addEventListener("click", async () => {
  if (!selectedFiles.length) return setStatus("Select at least one .docx file first.", true);

  setStatus(`Generating summaries for ${selectedFiles.length} file(s) — this can take a minute for a large batch...`);
  generateBtn.disabled = true;
  resultsPanel.hidden = true;

  const formData = new FormData();
  for (const f of selectedFiles) formData.append("files", f);

  try {
    const res = await fetch("/api/generate", { method: "POST", body: formData });
    const data = await res.json();
    if (!res.ok) return setStatus(data.error || "Generation failed.", true);

    renderResults(data);
    setStatus(`Done — ${data.patient_count} patient(s) summarized.`);
  } catch (err) {
    setStatus("Network error: " + err.message, true);
  } finally {
    generateBtn.disabled = selectedFiles.length === 0;
  }
});

function renderResults(data) {
  document.getElementById("resultCount").textContent = data.patient_count;
  document.getElementById("patientPdfLink").href = data.patient_pdf_url;
  document.getElementById("ageTrendPdfLink").href = data.age_trend_pdf_url;

  const errorsBlock = document.getElementById("errorsBlock");
  const errorsList = document.getElementById("errorsList");
  const allErrors = [
    ...(data.skipped_files || []).map((name) => `${name}: skipped (not a .docx file)`),
    ...data.parse_errors.map((e) => `${e.file}: ${e.error}`),
    ...data.summary_errors.map((e) => `${e.patient_id || e.band}: ${e.error}`),
  ];
  if (allErrors.length) {
    errorsList.innerHTML = allErrors.map((e) => `<li>${escapeHtml(e)}</li>`).join("");
    errorsBlock.hidden = false;
  } else {
    errorsBlock.hidden = true;
  }

  const ageBandBody = document.getElementById("ageBandBody");
  ageBandBody.innerHTML = data.age_band_summaries.map((b) => `
    <tr>
      <td>${escapeHtml(b.band)}</td>
      <td>${b.patient_count}</td>
      <td>${b.aggregate_stats.average_bmi ?? "—"}</td>
      <td>${b.aggregate_stats.pct_elevated_blood_pressure}%</td>
      <td>${b.aggregate_stats.pct_elevated_cholesterol}%</td>
      <td>${b.aggregate_stats.pct_elevated_fasting_glucose}%</td>
    </tr>
  `).join("");

  const patientBody = document.getElementById("patientBody");
  patientBody.innerHTML = data.patient_summaries.map((p) => `
    <tr>
      <td>${escapeHtml(p.patient_name)}</td>
      <td>${escapeHtml(p.patient_id)}</td>
      <td>${escapeHtml(p.latest_age)}</td>
      <td>${escapeHtml((p.key_flags || []).join("; ")) || "—"}</td>
    </tr>
  `).join("");

  resultsPanel.hidden = false;
}

function setStatus(msg, isError = false) {
  statusEl.textContent = msg;
  statusEl.classList.toggle("error", isError);
}

const askInput = document.getElementById("askInput");
const askBtn = document.getElementById("askBtn");
const askStatusEl = document.getElementById("askStatus");
const askResult = document.getElementById("askResult");

askInput.addEventListener("keydown", (e) => { if (e.key === "Enter") askBtn.click(); });

askBtn.addEventListener("click", async () => {
  const question = askInput.value.trim();
  if (!question) return setAskStatus("Type a question first.", true);

  setAskStatus("Retrieving relevant visit records and asking...");
  askBtn.disabled = true;
  askResult.hidden = true;

  try {
    const res = await fetch("/api/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question }),
    });
    const data = await res.json();
    if (!res.ok) return setAskStatus(data.error || "Could not answer that.", true);

    renderAskResult(data);
    setAskStatus("");
  } catch (err) {
    setAskStatus("Network error: " + err.message, true);
  } finally {
    askBtn.disabled = false;
  }
});

function renderAskResult(data) {
  document.getElementById("askAnswer").textContent = data.answer || "(no answer returned)";
  document.getElementById("askMeta").textContent =
    `Retrieved ${data.chunks_used} of ${data.chunks_considered} visit record(s) on file.`;

  const sourcesEl = document.getElementById("askSources");
  sourcesEl.innerHTML = (data.sources || [])
    .map((s) => `<li>${escapeHtml(s.patient_name)} (${escapeHtml(s.patient_id)}) — ${escapeHtml(s.visit_label)}</li>`)
    .join("");

  askResult.hidden = false;
}

function setAskStatus(msg, isError = false) {
  askStatusEl.textContent = msg;
  askStatusEl.classList.toggle("error", isError);
}

function escapeHtml(str) {
  if (str === undefined || str === null) return "";
  return String(str).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
