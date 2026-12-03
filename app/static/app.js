(() => {
  "use strict";
  const $ = (s, r = document) => r.querySelector(s);
  const state = {
    jobs: [],
    filter: "all",
    search: "",
    editingId: null,
    refreshTimer: null,
    uploading: false,
    settings: null,
  };
  const labels = {
    queued: "Ausstehend",
    processing: "Wird ausgelesen",
    review: "Prüfung nötig",
    confirmed: "Bestätigt",
    failed: "Fehlgeschlagen",
  };
  const el = {
    list: $("#jobList"),
    empty: $("#emptyState"),
    messages: $("#uploadMessages"),
    progress: $("#uploadProgress"),
    progressBar: $("#progressBar"),
    progressText: $("#progressText"),
    settings: $("#settingsDialog"),
    edit: $("#editDialog"),
  };
  const text = (value) => (value == null || value === "" ? "–" : String(value));
  function message(container, value, success = false) {
    const item = document.createElement("div");
    item.className = `message${success ? " success" : ""}`;
    item.textContent = value;
    container.append(item);
  }
  async function request(url, options = {}) {
    const response = await fetch(url, options);
    if (!response.ok) {
      let detail = `HTTP ${response.status}`;
      try {
        const payload = await response.json();
        detail = Array.isArray(payload.detail)
          ? payload.detail.map((item) => item.msg || String(item)).join(" ")
          : payload.detail || detail;
      } catch (_) {}
      throw new Error(detail);
    }
    return response.status === 204 ? null : response.json();
  }
  function formatDate(value) {
    if (!value) return "Zeitpunkt unbekannt";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return value;
    if (!/(?:Z|[+-]\d\d:\d\d)$/i.test(value))
      return `${value.replace("T", " ")} (Zeitzone unbekannt)`;
    return new Intl.DateTimeFormat("de-DE", {
      dateStyle: "medium",
      timeStyle: "medium",
    }).format(date);
  }
  function badge(status) {
    const item = document.createElement("span");
    item.className = `badge status-${status}`;
    item.textContent = labels[status] || status;
    return item;
  }
  function values(job) {
    return (
      (job.readings || [])
        .filter((row) => row && row.value != null)
        .map((row) =>
          `${row.register ? `${row.register}: ` : ""}${row.value} ${row.unit || ""}`.trim(),
        )
        .join(" · ") || "Noch keine Werte"
    );
  }
  function renderJobs() {
    el.list.replaceChildren();
    const query = state.search.toLocaleLowerCase("de");
    const jobs = state.jobs.filter(
      (job) =>
        (state.filter === "all" || job.status === state.filter) &&
        [job.filename, job.meter_number, values(job)]
          .join(" ")
          .toLocaleLowerCase("de")
          .includes(query),
    );
    el.empty.hidden = jobs.length > 0;
    for (const job of jobs) {
      const card = document.createElement("article");
      card.className = "job";
      const image = document.createElement("img");
      image.src = `/api/jobs/${encodeURIComponent(job.id)}/image`;
      image.alt = `Vorschau: ${text(job.filename)}`;
      image.loading = "lazy";
      image.onerror = () => {
        image.removeAttribute("src");
        image.alt = "Vorschau nicht verfügbar";
      };
      const main = document.createElement("div");
      main.className = "job-main";
      const title = document.createElement("div");
      title.className = "job-title";
      title.textContent = job.meter_number || job.filename;
      const meta = document.createElement("div");
      meta.className = "job-meta";
      meta.textContent = `${job.meter_type === "electricity" ? "Strom" : job.meter_type === "gas" ? "Gas" : "Zählertyp offen"} · ${job.captured_at ? `Ablesezeit: ${formatDate(job.captured_at)}` : `Uploadzeit: ${formatDate(job.uploaded_at)}`}`;
      const value = document.createElement("div");
      value.className = "job-value";
      value.textContent = job.error ? `Fehler: ${job.error}` : values(job);
      main.append(title, meta, value);
      const action = document.createElement("button");
      action.className = "button secondary";
      action.type = "button";
      action.textContent =
        job.status === "failed"
          ? "Fehler ansehen"
          : job.status === "review"
            ? "Prüfen"
            : "Details";
      action.addEventListener("click", () => openEdit(job));
      card.append(image, main, badge(job.status), action);
      el.list.append(card);
    }
  }
  function setConnection(settings) {
    const node = $("#connectionState");
    if (settings?.paused) {
      node.textContent = "Warteschlange pausiert";
      node.classList.remove("online");
    } else {
      node.textContent = "Verbunden";
      node.classList.add("online");
    }
  }
  async function refresh({ stats = true } = {}) {
    if (el.edit.open) return;
    try {
      const tasks = [request("/api/jobs"), request("/api/settings")];
      if (stats) tasks.push(request("/api/stats"));
      const [jobs, settings, counts] = await Promise.all(tasks);
      state.jobs = Array.isArray(jobs) ? jobs : [];
      state.settings = settings;
      renderJobs();
      if (counts) {
        $("#statQueued").textContent =
          (counts.queued || 0) + (counts.processing || 0);
        $("#statReview").textContent = counts.review || 0;
        $("#statConfirmed").textContent = counts.confirmed || 0;
        $("#statFailed").textContent = counts.failed || 0;
      }
      setConnection(settings);
    } catch (_) {
      $("#connectionState").textContent = "Server nicht erreichbar";
      $("#connectionState").classList.remove("online");
    }
  }
  async function uploadFiles(files) {
    if (state.uploading) {
      message(
        el.messages,
        "Ein Upload läuft bereits. Bitte warte, bis er abgeschlossen ist.",
      );
      return;
    }
    const chosen = Array.from(files);
    if (!chosen.length) return;
    if (chosen.length > 100) {
      message(
        el.messages,
        "Bitte höchstens 100 Fotos auf einmal auswählen. Es wurde nichts hochgeladen.",
      );
      return;
    }
    state.uploading = true;
    el.messages.replaceChildren();
    el.progress.hidden = false;
    try {
      for (let i = 0; i < chosen.length; i += 1) {
        const file = chosen[i];
        el.progressBar.style.width = `${Math.round((i / chosen.length) * 100)}%`;
        el.progressText.textContent = `${i + 1} von ${chosen.length}: ${file.name}`;
        const data = new FormData();
        data.append("files", file);
        data.append("mode", $("#uploadMode").value);
        try {
          const result = await request("/api/upload", {
            method: "POST",
            body: data,
          });
          if (result.duplicates?.length)
            message(el.messages, `${file.name}: bereits vorhanden.`);
          if (result.rejected?.length)
            result.rejected.forEach((item) =>
              message(el.messages, `${item.filename}: ${item.error}`),
            );
          if (result.accepted?.length)
            message(el.messages, `${file.name}: hinzugefügt.`, true);
        } catch (error) {
          message(el.messages, `${file.name}: ${error.message}`);
        }
      }
      el.progressBar.style.width = "100%";
      el.progressText.textContent = `${chosen.length} Datei(en) verarbeitet.`;
      await refresh();
    } finally {
      state.uploading = false;
      setTimeout(() => {
        if (!state.uploading) el.progress.hidden = true;
      }, 2500);
    }
  }
  function addReading(reading = {}) {
    const fragment = $("#readingTemplate").content.cloneNode(true);
    const row = fragment.querySelector(".reading-row");
    row.querySelector('[data-key="register"]').value = reading.register || "";
    row.querySelector('[data-key="value"]').value = reading.value || "";
    row.querySelector('[data-key="unit"]').value = reading.unit || ($("#editForm").meter_type.value === "gas" ? "m³" : "kWh");
    row
      .querySelector(".remove-reading")
      .addEventListener("click", () => row.remove());
    $("#readings").append(fragment);
  }
  function setEditDisabled(disabled) {
    $("#editForm")
      .querySelectorAll(
        "input, select, textarea, #addReadingButton, .remove-reading",
      )
      .forEach((field) => {
        field.disabled = disabled;
      });
    $("#saveDraftButton").hidden = disabled;
    $("#saveJobButton").hidden = disabled;
  }
  function openEdit(job) {
    state.editingId = job.id;
    $("#editTitle").textContent = job.meter_number || job.filename;
    $("#editImage").src = `/api/jobs/${encodeURIComponent(job.id)}/image`;
    $("#editFilename").textContent = job.filename;
    $("#originalDownload").href =
      `/api/jobs/${encodeURIComponent(job.id)}/original`;
    const form = $("#editForm");
    form.meter_type.value = job.meter_type || "";
    form.meter_number.value = job.meter_number || "";
    form.captured_at.value = job.captured_at || "";
    form.notes.value = job.notes || "";
    $("#readings").replaceChildren();
    (job.readings?.length ? job.readings : [{}]).forEach(addReading);
    const busy = ["queued", "processing"].includes(job.status);
    setEditDisabled(busy);
    $("#editError").replaceChildren();
    if (busy)
      message(
        $("#editError"),
        "Dieses Foto wird noch verarbeitet und kann derzeit nicht bearbeitet werden.",
      );
    $("#retryJobButton").hidden = !["failed", "review"].includes(job.status);
    $("#deleteJobButton").hidden = job.status === "processing";
    $("#saveJobButton").textContent =
      job.status === "confirmed" ? "Bestätigung erneuern" : "Bestätigen";
    el.edit.showModal();
  }
  function editPayload(confirmed) {
    const form = $("#editForm");
    const readings = Array.from($("#readings").querySelectorAll(".reading-row"))
      .map((row) => ({
        register:
          row.querySelector('[data-key="register"]').value.trim() || null,
        value: row.querySelector('[data-key="value"]').value.trim() || null,
        unit: row.querySelector('[data-key="unit"]').value,
      }))
      .filter((row) => row.value || row.register);
    return {
      meter_type: form.meter_type.value || null,
      meter_number: form.meter_number.value.trim() || null,
      captured_at: form.captured_at.value.trim() || null,
      notes: form.notes.value.trim(),
      readings,
      confirmed,
    };
  }
  async function saveEdit(event) {
    event.preventDefault();
    const errors = $("#editError");
    errors.replaceChildren();
    try {
      await request(`/api/jobs/${encodeURIComponent(state.editingId)}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(
          editPayload(event.submitter?.dataset.confirmed === "true"),
        ),
      });
      el.edit.close();
      await refresh();
    } catch (error) {
      message(errors, error.message);
    }
  }
  async function loadSettings() {
    try {
      const settings = await request("/api/settings");
      state.settings = settings;
      const form = $("#settingsForm");
      [
        "ollama_url",
        "model",
        "timeout_seconds",
        "night_start",
        "night_end",
        "timezone",
      ].forEach((key) => {
        form[key].value = settings[key] ?? "";
      });
      form.paused.checked = Boolean(settings.paused);
    } catch (error) {
      $("#testResult").textContent =
        `Einstellungen konnten nicht geladen werden: ${error.message}`;
    }
  }
  async function saveSettings(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const payload = Object.fromEntries(new FormData(form).entries());
    payload.timeout_seconds = Number(payload.timeout_seconds);
    payload.paused = form.paused.checked;
    try {
      await request("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      el.settings.close();
      await refresh();
    } catch (error) {
      $("#testResult").textContent =
        `Speichern fehlgeschlagen: ${error.message}`;
    }
  }
  async function testConnection() {
    const form = $("#settingsForm");
    const out = $("#testResult");
    out.textContent = "Verbindung wird getestet…";
    try {
      const result = await request("/api/ollama/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ollama_url: form.ollama_url.value,
          model: form.model.value,
        }),
      });
      out.textContent = result.ok
        ? `Erreichbar${result.vision === false ? " – das Modell meldet keine Bildunterstützung." : ""}${result.models?.length ? ` (${result.models.length} Modelle gefunden)` : ""}`
        : "Verbindung nicht erfolgreich.";
    } catch (error) {
      out.textContent = `Test fehlgeschlagen: ${error.message}`;
    }
  }
  $("#fileInput").addEventListener("change", (event) => {
    uploadFiles(event.target.files);
    event.target.value = "";
  });
  ["dragenter", "dragover"].forEach((type) =>
    $("#dropzone").addEventListener(type, (event) => {
      event.preventDefault();
      $("#dropzone").classList.add("dragging");
    }),
  );
  ["dragleave", "drop"].forEach((type) =>
    $("#dropzone").addEventListener(type, (event) => {
      event.preventDefault();
      $("#dropzone").classList.remove("dragging");
    }),
  );
  $("#dropzone").addEventListener("drop", (event) =>
    uploadFiles(event.dataTransfer.files),
  );
  $("#statusFilters").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-status]");
    if (!button) return;
    state.filter = button.dataset.status;
    $("#statusFilters")
      .querySelectorAll("button")
      .forEach((node) => node.classList.toggle("active", node === button));
    renderJobs();
  });
  $("#searchInput").addEventListener("input", (event) => {
    state.search = event.target.value;
    renderJobs();
  });
  $("#settingsButton").addEventListener("click", async () => {
    $("#testResult").textContent = "";
    await loadSettings();
    el.settings.showModal();
  });
  document
    .querySelectorAll("[data-close]")
    .forEach((button) =>
      button.addEventListener("click", () =>
        $(`#${button.dataset.close}`).close(),
      ),
    );
  $("#settingsForm").addEventListener("submit", saveSettings);
  $("#testConnectionButton").addEventListener("click", testConnection);
  $("#addReadingButton").addEventListener("click", () => addReading());
  $("#editForm").addEventListener("submit", saveEdit);
  $("#editForm").meter_type.addEventListener("change", (event) => {
    const unit = event.target.value === "gas" ? "m³" : "kWh";
    $("#readings")
      .querySelectorAll('[data-key="unit"]')
      .forEach((field) => {
        field.value = unit;
      });
  });
  $("#retryJobButton").addEventListener("click", async () => {
    try {
      await request(`/api/jobs/${encodeURIComponent(state.editingId)}/retry`, {
        method: "POST",
      });
      el.edit.close();
      await refresh();
    } catch (error) {
      message($("#editError"), error.message);
    }
  });
  $("#deleteJobButton").addEventListener("click", async () => {
    if (!confirm("Dieses Zählerfoto wirklich löschen?")) return;
    try {
      await request(`/api/jobs/${encodeURIComponent(state.editingId)}`, {
        method: "DELETE",
      });
      el.edit.close();
      await refresh();
    } catch (error) {
      message($("#editError"), error.message);
    }
  });
  $("#startQueueButton").addEventListener("click", async () => {
    try {
      await request("/api/queue/start", { method: "POST" });
      if (state.settings?.paused)
        message(
          el.messages,
          "Warteschlange ist pausiert: Aufträge wurden auf „Jetzt“ gesetzt, starten aber erst nach dem Fortsetzen.",
        );
      await refresh();
    } catch (error) {
      message(el.messages, `Warteschlange: ${error.message}`);
    }
  });
  $("#exportAllButton").addEventListener("click", () => {
    window.location.assign("/api/export.csv?confirmed_only=false");
  });
  refresh();
  state.refreshTimer = window.setInterval(refresh, 10000);
  window.addEventListener("beforeunload", () =>
    clearInterval(state.refreshTimer),
  );
})();
