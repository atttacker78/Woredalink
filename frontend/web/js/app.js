const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];

function showPage(name) {
  $$(".page").forEach(page => page.classList.toggle("active", page.id === `page-${name}`));
  $$(".nav-link").forEach(link => link.classList.toggle("active", link.dataset.page === name));
  const labels = {overview:"Overview", resolve:"Find a place", batch:"Match a file", compare:"Compare files"};
  $("#breadcrumb-page").textContent = labels[name] || "Overview";
  window.scrollTo({top:0, behavior:"smooth"});
}
$$(".nav-link").forEach(button => button.addEventListener("click", () => showPage(button.dataset.page)));
$$("[data-go]").forEach(button => button.addEventListener("click", () => showPage(button.dataset.go)));

function formatNumber(value) {
  return Number(value || 0).toLocaleString();
}
async function loadSystemStatus() {
  try {
    const [healthResponse, statsResponse] = await Promise.all([fetch("/health"), fetch("/stats")]);
    if (!healthResponse.ok || !statsResponse.ok) throw new Error("API returned an error");
    const health = await healthResponse.json();
    const stats = await statsResponse.json();
    $("#sidebar-status").textContent = health.status === "ok" ? "Connected" : "Needs attention";
    $(".status-dot").classList.toggle("ok", health.status === "ok");
    $("#health-pill").textContent = health.status === "ok" ? "Operational" : "Attention";
    $("#health-pill").className = `pill ${health.status === "ok" ? "ok" : "pending"}`;
    $("#health-api").textContent = "Connected";
    $("#health-db").textContent = health.database_integrity || "Unknown";
    $("#health-version").textContent = health.api_version || "—";
    $("#stat-entities").textContent = formatNumber(stats.geographic_entities);
    $("#stat-records").textContent = formatNumber(stats.source_records);
    $("#stat-candidates").textContent = formatNumber(stats.candidate_pairs);
    $("#stat-decisions").textContent = formatNumber(stats.matching_decisions);
  } catch (error) {
    $("#sidebar-status").textContent = "Not connected";
    $(".status-dot").classList.remove("ok");
    $("#health-pill").textContent = "Unavailable";
    $("#health-pill").className = "pill bad";
    $("#health-api").textContent = "Unavailable";
    $("#health-note").textContent = "Start the FastAPI server and refresh this page.";
  }
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, char => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#039;"}[char]));
}
function decisionClass(decision) {
  if (decision === "SAME_ENTITY") return "ok";
  if (decision === "UNRESOLVED") return "pending";
  return "bad";
}
$("#resolve-form").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const data = Object.fromEntries(new FormData(form).entries());
  const lat = data.latitude.trim();
  const lon = data.longitude.trim();
  const errorBox = $("#resolve-error");
  const results = $("#resolve-results");
  errorBox.classList.add("hidden");
  results.classList.add("hidden");

  if ((lat && !lon) || (!lat && lon)) {
    errorBox.textContent = "Enter both latitude and longitude, or leave both empty.";
    errorBox.classList.remove("hidden");
    return;
  }
  const payload = {
    admin_level: Number(data.admin_level),
    name: data.name.trim(),
    source_name: data.source_name.trim() || "WoredaLink Web",
    code: data.code.trim() || null,
    parent_name: data.parent_name.trim() || null,
    parent_code: data.parent_code.trim() || null,
    grandparent_name: data.grandparent_name.trim() || null,
    grandparent_code: data.grandparent_code.trim() || null,
    latitude: lat ? Number(lat) : null,
    longitude: lon ? Number(lon) : null,
    persist: form.elements.persist.checked
  };
  const button = $("#resolve-button");
  button.disabled = true;
  button.textContent = "Resolving…";
  try {
    const response = await fetch("/resolve", {
      method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(payload)
    });
    const body = await response.json();
    if (!response.ok) throw new Error(body.detail || `Request failed (${response.status})`);
    renderResult(body, payload.name);
    results.classList.remove("hidden");
    if (payload.persist) loadSystemStatus();
  } catch (error) {
    errorBox.textContent = error.message || "Could not resolve this place.";
    errorBox.classList.remove("hidden");
  } finally {
    button.disabled = false;
    button.innerHTML = 'Resolve place <span>→</span>';
  }
});

function renderResult(data, submittedName) {
  const decision = data.decision || data.overall_decision || "UNRESOLVED";
  $("#result-title").textContent = submittedName;
  $("#result-decision").textContent = decision;
  $("#result-decision").className = `pill ${decisionClass(decision)}`;
  $("#result-summary").textContent = data.message || data.summary || "Review the candidates and evidence below. A retrieval score is a ranking heuristic, not a probability.";
  const candidates = Array.isArray(data.candidates) ? data.candidates : [];
  $("#candidate-rows").innerHTML = candidates.length ? candidates.map(candidate => `
    <tr>
      <td><strong>${escapeHtml(candidate.name || candidate.preferred_name || "Unnamed candidate")}</strong></td>
      <td>${escapeHtml(candidate.admin_level ?? "—")}</td>
      <td><span class="pill ${decisionClass(candidate.decision)}">${escapeHtml(candidate.decision || "—")}</span></td>
      <td>${candidate.retrieval_score == null ? "—" : escapeHtml(candidate.retrieval_score)}</td>
      <td>${escapeHtml(candidate.entity_id || "—")}</td>
    </tr>`).join("") : '<tr><td colspan="5">No candidate details were returned.</td></tr>';
  $("#raw-result").textContent = JSON.stringify(data, null, 2);
}
loadSystemStatus();
