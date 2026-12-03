(() => {
  "use strict";
  const $ = (s, r = document) => r.querySelector(s);
  const state = {
    jobs: [],
    filter: "all",
    search: "",
    editingId: null,
    settings: null,
    uploading: false,
  };
  const labels = {
    queued: "Ausstehend",
    processing: "Wird ausgelesen",
    review: "Prüfung nötig",
    confirmed: "Bestätigt",
    failed: "Fehlgeschlagen",
  };
  const docLabels = {
    meter_photo: "Zählerfoto",
    reading_form: "Ableseformular",
    other: "Sonstiges",
    unknown: "Unbekannt",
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
  const metersOf = (job) =>
    Array.isArray(job.meters)
      ? job.meters
      : [
          {
            meter_type: job.meter_type || null,
            meter_number: job.meter_number || null,
            readings: job.readings || [],
            notes: "",
            reading_date: null,
          },
        ];
  const meterType = (type) =>
    type === "electricity"
      ? "Strom"
      : type === "gas"
        ? "Gas"
        : "Zählertyp offen";
  function message(container, value, success = false) {
    const item = document.createElement("div");
    item.className = "message" + (success ? " success" : "");
    item.textContent = value;
    container.append(item);
  }
  async function request(url, options = {}) {
    const response = await fetch(url, options);
    if (!response.ok) {
      let detail = `HTTP ${response.status}`;
      try {
        const p = await response.json();
        detail = Array.isArray(p.detail)
          ? p.detail.map((x) => x.msg || String(x)).join(" ")
          : p.detail || detail;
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
  function readingsText(meters) {
    return (
      meters
        .flatMap((meter) =>
          (meter.readings || [])
            .filter((row) => row && row.value != null)
            .map((row) =>
              `${meter.meter_number ? meter.meter_number + ": " : ""}${row.register ? row.register + " " : ""}${row.value} ${row.unit || ""}`.trim(),
            ),
        )
        .join(" · ") || "Noch keine Werte"
    );
  }
  function badge(value, kind) {
    const node = document.createElement("span");
    node.className = "badge " + kind;
    node.textContent = value;
    return node;
  }
  function warningsNode(warnings) {
    const box = document.createElement("div");
    box.className = "warning-banner";
    const title = document.createElement("strong");
    title.textContent = "Hinweis zur Prüfung";
    const list = document.createElement("ul");
    warnings.forEach((warning) => {
      const item = document.createElement("li");
      item.textContent = warning;
      list.append(item);
    });
    box.append(title, list);
    return box;
  }
  function renderJobs() {
    el.list.replaceChildren();
    const query = state.search.toLocaleLowerCase("de");
    const jobs = state.jobs.filter((job) => {
      const meters = metersOf(job);
      const searchable = [
        job.filename,
        job.filename_meter_hint,
        job.notes,
        job.document_type,
        ...meters.flatMap((m) => [
          m.meter_number,
          m.meter_type,
          m.notes,
          m.reading_date,
          ...(m.readings || []).map(
            (r) => `${r.register || ""} ${r.value || ""} ${r.unit || ""}`,
          ),
        ]),
      ]
        .join(" ")
        .toLocaleLowerCase("de");
      return (
        (state.filter === "all" || job.status === state.filter) &&
        searchable.includes(query)
      );
    });
    el.empty.hidden = jobs.length > 0;
    jobs.forEach((job) => {
      const meters = metersOf(job),
        card = document.createElement("article"),
        image = document.createElement("img"),
        main = document.createElement("div"),
        title = document.createElement("div"),
        meta = document.createElement("div"),
        value = document.createElement("div"),
        badges = document.createElement("div"),
        action = document.createElement("button");
      card.className = "job";
      image.src = `/api/jobs/${encodeURIComponent(job.id)}/image`;
      image.alt = `Vorschau: ${job.filename || "Zählerfoto"}`;
      image.loading = "lazy";
      image.onerror = () => {
        image.removeAttribute("src");
        image.alt = "Vorschau nicht verfügbar";
      };
      main.className = "job-main";
      title.className = "job-title";
      title.textContent =
        meters
          .map((m) => m.meter_number)
          .filter(Boolean)
          .join(", ") || job.filename;
      meta.className = "job-meta";
      const types = [
        ...new Set(meters.map((m) => meterType(m.meter_type))),
      ].join(", ");
      meta.textContent = `${types} · ${job.captured_at ? "Erfasst: " + formatDate(job.captured_at) : "Upload: " + formatDate(job.uploaded_at)}${job.captured_source ? " · Quelle: " + job.captured_source : ""}`;
      value.className = "job-value";
      value.textContent = job.error
        ? "Fehler: " + job.error
        : readingsText(meters);
      badges.className = "job-badges";
      badges.append(
        badge(
          docLabels[job.document_type] || docLabels.unknown,
          "document-badge",
        ),
        badge(labels[job.status] || job.status, "status-" + job.status),
      );
      main.append(title, meta, value);
      if (job.warnings?.length) main.append(warningsNode(job.warnings));
      action.className = "button secondary";
      action.type = "button";
      action.textContent =
        job.status === "failed"
          ? "Fehler ansehen"
          : job.status === "review"
            ? "Prüfen"
            : "Details";
      action.addEventListener("click", () => openEdit(job));
      card.append(image, main, badges, action);
      el.list.append(card);
    });
  }
  function setConnection(settings) {
    const node = $("#connectionState");
    node.textContent = settings?.paused
      ? "Warteschlange pausiert"
      : "Verbunden";
    node.classList.toggle("online", !settings?.paused);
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
      setConnection(settings);
      if (counts) {
        $("#statQueued").textContent =
          (counts.queued || 0) + (counts.processing || 0);
        $("#statReview").textContent = counts.review || 0;
        $("#statConfirmed").textContent = counts.confirmed || 0;
        $("#statFailed").textContent = counts.failed || 0;
      }
    } catch (_) {
      $("#connectionState").textContent = "Server nicht erreichbar";
      $("#connectionState").classList.remove("online");
    }
  }
  function addReading(container, reading = {}) {
    const fragment = $("#readingTemplate").content.cloneNode(true),
      row = fragment.querySelector(".reading-row");
    row.querySelector('[data-key="register"]').value = reading.register || "";
    row.querySelector('[data-key="value"]').value = reading.value || "";
    row.querySelector('[data-key="unit"]').value = reading.unit || "";
    row
      .querySelector(".remove-reading")
      .addEventListener("click", () => row.remove());
    container.append(fragment);
  }
  function renumber() {
    const cards = $("#meters").querySelectorAll(".meter-card");
    cards.forEach((card, index) => {
      $(".meter-card-title", card).textContent = `Zähler ${index + 1}`;
      $(".remove-meter", card).hidden = cards.length === 1;
    });
  }
  function addMeter(meter = {}) {
    const fragment = $("#meterTemplate").content.cloneNode(true),
      card = fragment.querySelector(".meter-card");
    ["meter_type", "meter_number", "reading_date", "notes"].forEach((key) => {
      card.querySelector(`[data-key="${key}"]`).value = meter[key] || "";
    });
    $(".remove-meter", card).addEventListener("click", () => {
      card.remove();
      renumber();
    });
    $(".add-reading", card).addEventListener("click", () =>
      addReading($(".readings", card)),
    );
    (meter.readings?.length ? meter.readings : [{}]).forEach((reading) =>
      addReading($(".readings", card), reading),
    );
    if (meter.warnings?.length) card.append(warningsNode(meter.warnings));
    $("#meters").append(fragment);
    renumber();
  }
  function showWarnings(job) {
    const warnings = job.warnings || [],
      box = $("#editWarnings"),
      acknowledgement = $("#warningsAcknowledgement"),
      form = $("#editForm");
    box.replaceChildren();
    box.hidden = !warnings.length;
    if (warnings.length) {
      const node = warningsNode(warnings);
      while (node.firstChild) box.append(node.firstChild);
    }
    acknowledgement.hidden = !warnings.length;
    form.elements.warnings_acknowledged.checked = Boolean(
      job.warnings_acknowledged,
    );
  }
  function setEditDisabled(disabled) {
    $("#editForm")
      .querySelectorAll(
        "input, select, textarea, #addMeterButton, .remove-meter, .add-reading, .remove-reading",
      )
      .forEach((field) => {
        field.disabled = disabled;
      });
    [
      "#saveDraftButton",
      "#saveJobButton",
      "#rotateLeftButton",
      "#rotateRightButton",
    ].forEach((id) => {
      $(id).hidden = disabled;
    });
  }
  function openEdit(job) {
    state.editingId = job.id;
    const form = $("#editForm"),
      meters = metersOf(job),
      busy = ["queued", "processing"].includes(job.status);
    $("#editTitle").textContent =
      meters
        .map((m) => m.meter_number)
        .filter(Boolean)
        .join(", ") || job.filename;
    $("#editImage").src = `/api/jobs/${encodeURIComponent(job.id)}/image`;
    $("#editFilename").textContent = job.filename_meter_hint
      ? `${job.filename} · Nummernhinweis aus Dateiname: ${job.filename_meter_hint}`
      : job.filename;
    $("#originalDownload").href =
      `/api/jobs/${encodeURIComponent(job.id)}/original`;
    $("#modelResponseDownload").href = `/api/jobs/${encodeURIComponent(job.id)}/model-response`;
    form.elements.document_type.value = job.document_type || "unknown";
    form.elements.captured_at.value = job.captured_at || "";
    form.elements.notes.value = job.notes || "";
    $("#captureMetadata").textContent =
      `Aufnahmezeit: ${formatDate(job.captured_at)} · Quelle: ${job.captured_source || "nicht vorhanden"}${job.filename_captured_at ? " · Dateiname-Zeit: " + formatDate(job.filename_captured_at) : ""}`;
    $("#meters").replaceChildren();
    meters.forEach(addMeter);
    showWarnings(job);
    setEditDisabled(busy);
    $("#editError").replaceChildren();
    if (job.error) message($("#editError"), job.error);
    if (busy)
      message(
        $("#editError"),
        "Dieses Foto wird noch verarbeitet und kann derzeit nicht bearbeitet oder gedreht werden.",
      );
    $("#retryJobButton").hidden = !["failed", "review"].includes(job.status);
    $("#deleteJobButton").hidden = job.status === "processing";
    $("#saveJobButton").textContent =
      job.status === "confirmed" ? "Bestätigung erneuern" : "Bestätigen";
    el.edit.showModal();
  }
  function editPayload(confirmed) {
    const form = $("#editForm");
    const meters = Array.from($("#meters").querySelectorAll(".meter-card")).map(
      (card) => ({
        meter_type: card.querySelector('[data-key="meter_type"]').value || null,
        meter_number:
          card.querySelector('[data-key="meter_number"]').value.trim() || null,
        reading_date:
          card.querySelector('[data-key="reading_date"]').value || null,
        notes: card.querySelector('[data-key="notes"]').value.trim(),
        readings: Array.from(
          $(".readings", card).querySelectorAll(".reading-row"),
        )
          .map((row) => ({
            register:
              row.querySelector('[data-key="register"]').value.trim() || null,
            value: row.querySelector('[data-key="value"]').value.trim() || null,
            unit: row.querySelector('[data-key="unit"]').value || null,
          }))
          .filter((row) => row.value || row.register),
      }),
    );
    return {
      meters,
      document_type: form.elements.document_type.value,
      notes: form.elements.notes.value.trim(),
      captured_at: form.elements.captured_at.value.trim() || null,
      confirmed,
      warnings_acknowledged: form.elements.warnings_acknowledged.checked,
    };
  }
  async function saveEdit(event) {
    event.preventDefault();
    const confirmed = event.submitter?.dataset.confirmed === "true",
      errors = $("#editError");
    errors.replaceChildren();
    if (
      confirmed &&
      !$("#warningsAcknowledgement").hidden &&
      !$("#editForm").elements.warnings_acknowledged.checked
    )
      return message(
        errors,
        "Bitte bestätige zuerst, dass du die Hinweise geprüft hast.",
      );
    try {
      await request(`/api/jobs/${encodeURIComponent(state.editingId)}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(editPayload(confirmed)),
      });
      el.edit.close();
      await refresh();
    } catch (error) {
      message(errors, error.message);
      if (error.message.includes("Prüfhinweise"))
        $("#warningsAcknowledgement").hidden = false;
    }
  }
  async function rotate(degrees) {
    const errors = $("#editError");
    errors.replaceChildren();
    try {
      const updated = await request(
        `/api/jobs/${encodeURIComponent(state.editingId)}/rotate`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ degrees }),
        },
      );
      const i = state.jobs.findIndex((job) => job.id === updated.id);
      if (i >= 0) state.jobs[i] = updated;
      $("#editImage").src =
        `/api/jobs/${encodeURIComponent(state.editingId)}/image?rotation=${encodeURIComponent(updated.rotation_clockwise || 0)}&t=${Date.now()}`;
      showWarnings(updated);
      $("#retryJobButton").hidden = !["failed", "review"].includes(
        updated.status,
      );
      $("#saveJobButton").textContent = "Bestätigen";
      message(
        errors,
        "Vorschau gedreht. Eingaben bleiben erhalten; eine frühere Bestätigung wurde aufgehoben.",
        true,
      );
    } catch (error) {
      message(errors, error.message);
    }
  }
  async function uploadFiles(files) {
    if (state.uploading)
      return message(
        el.messages,
        "Ein Upload läuft bereits. Bitte warte, bis er abgeschlossen ist.",
      );
    const chosen = Array.from(files);
    if (!chosen.length) return;
    if (chosen.length > 100)
      return message(
        el.messages,
        "Bitte höchstens 100 Fotos auf einmal auswählen. Es wurde nichts hochgeladen.",
      );
    state.uploading = true;
    el.messages.replaceChildren();
    el.progress.hidden = false;
    try {
      for (let i = 0; i < chosen.length; i += 1) {
        const file = chosen[i],
          data = new FormData();
        el.progressBar.style.width = `${Math.round((i / chosen.length) * 100)}%`;
        el.progressText.textContent = `${i + 1} von ${chosen.length}: ${file.name}`;
        data.append("files", file);
        data.append("mode", $("#uploadMode").value);
        try {
          const result = await request("/api/upload", {
            method: "POST",
            body: data,
          });
          if (result.duplicates?.length)
            message(el.messages, `${file.name}: bereits vorhanden.`);
          result.rejected?.forEach((item) =>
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
  async function loadSettings() {
    try {
      const settings = await request("/api/settings"),
        form = $("#settingsForm");
      state.settings = settings;
      [
        "ollama_url",
        "model",
        "timeout_seconds",
        "night_start",
        "night_end",
        "timezone",
      ].forEach((key) => {
        form.elements[key].value = settings[key] ?? "";
      });
      form.elements.paused.checked = Boolean(settings.paused);
      form.elements.auto_rotate.checked = Boolean(settings.auto_rotate);
    } catch (error) {
      $("#testResult").textContent =
        `Einstellungen konnten nicht geladen werden: ${error.message}`;
    }
  }
  async function saveSettings(event) {
    event.preventDefault();
    const form = event.currentTarget,
      payload = Object.fromEntries(new FormData(form).entries());
    payload.timeout_seconds = Number(payload.timeout_seconds);
    payload.paused = form.elements.paused.checked;
    payload.auto_rotate = form.elements.auto_rotate.checked;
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
    const form = $("#settingsForm"),
      output = $("#testResult");
    output.textContent = "Verbindung wird getestet…";
    try {
      const result = await request("/api/ollama/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ollama_url: form.elements.ollama_url.value,
          model: form.elements.model.value,
        }),
      });
      output.textContent = result.ok
        ? `Erreichbar (${result.models?.length || 0} Modelle gefunden)`
        : "Verbindung nicht erfolgreich.";
    } catch (error) {
      output.textContent = `Test fehlgeschlagen: ${error.message}`;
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
  $("#addMeterButton").addEventListener("click", () => addMeter());
  $("#editForm").addEventListener("submit", saveEdit);
  $("#rotateLeftButton").addEventListener("click", () => rotate(270));
  $("#rotateRightButton").addEventListener("click", () => rotate(90));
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
      await refresh();
      if (state.settings?.paused)
        message(
          el.messages,
          "Die Aufträge sind auf Sofortverarbeitung gesetzt. Bitte die Pause in den Einstellungen aufheben.",
        );
    } catch (error) {
      message(el.messages, `Warteschlange: ${error.message}`);
    }
  });
  $("#exportAllButton").addEventListener("click", () =>
    window.location.assign("/api/export.csv?confirmed_only=false"),
  );
  refresh();
  const timer = window.setInterval(refresh, 10000);
  window.addEventListener("beforeunload", () => clearInterval(timer));
})();
