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
    sort: "newest",
    page: 1,
    pageSize: 25,
    selected: new Set(),
    bulkRunning: false,
    jobsSignature: "",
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
    list: $("#jobTableBody"),
    empty: $("#emptyState"),
    messages: $("#uploadMessages"),
    progress: $("#uploadProgress"),
    progressBar: $("#progressBar"),
    progressText: $("#progressText"),
    settings: $("#settingsDialog"),
    edit: $("#editDialog"),
    bulkMessages: $("#bulkMessages"),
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
  function readingsLines(meters) {
    return meters.flatMap((meter) =>
      (meter.readings || [])
        .filter((row) => row && row.value != null)
        .map((row) =>
          `${row.register ? row.register + ": " : ""}${row.value} ${row.unit || ""}`.trim(),
        ),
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
  function filteredSortedJobs() {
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
    jobs.sort((a, b) => {
      if (state.sort === "name")
        return (a.filename || "").localeCompare(b.filename || "", "de", {
          sensitivity: "base",
        });
      const direction = state.sort === "oldest" ? 1 : -1;
      return direction * String(a.uploaded_at || "").localeCompare(String(b.uploaded_at || ""));
    });
    return jobs;
  }
  function allWarnings(job) {
    return [
      ...(job.warnings || []),
      ...metersOf(job).flatMap((meter) => meter.warnings || []),
    ];
  }
  function appendLines(container, lines, emptyText) {
    if (!lines.length) {
      container.textContent = emptyText;
      container.classList.add("muted-cell");
      return;
    }
    lines.forEach((line) => {
      const item = document.createElement("span");
      item.textContent = line;
      container.append(item);
    });
  }
  function updateSelectionControls(filtered, pageJobs) {
    const count = state.selected.size;
    const filteredIds = new Set(filtered.map((job) => job.id));
    const hiddenCount = Array.from(state.selected).filter(
      (id) => !filteredIds.has(id),
    ).length;
    $("#selectionCount").textContent = `${count} ausgewählt${hiddenCount ? ` (${hiddenCount} außerhalb des Filters)` : ""}`;
    $("#selectFilteredButton").disabled = !filtered.length || state.bulkRunning;
    $("#clearSelectionButton").disabled = !count || state.bulkRunning;
    document
      .querySelectorAll("[data-bulk-action], #exportSelectionButton")
      .forEach((button) => {
        button.disabled = !count || state.bulkRunning;
      });
    const pageIds = pageJobs.map((job) => job.id);
    const selectedOnPage = pageIds.filter((id) => state.selected.has(id)).length;
    const checkbox = $("#selectPageCheckbox");
    checkbox.disabled = !pageIds.length || state.bulkRunning;
    checkbox.checked = Boolean(pageIds.length && selectedOnPage === pageIds.length);
    checkbox.indeterminate = selectedOnPage > 0 && selectedOnPage < pageIds.length;
  }
  function renderJobs() {
    el.list.replaceChildren();
    const jobs = filteredSortedJobs();
    const pageCount = Math.max(1, Math.ceil(jobs.length / state.pageSize));
    state.page = Math.min(state.page, pageCount);
    const start = (state.page - 1) * state.pageSize;
    const pageJobs = jobs.slice(start, start + state.pageSize);
    el.empty.hidden = jobs.length > 0;
    $("#jobList").hidden = !jobs.length;
    $("#pagination").hidden = !jobs.length;
    $("#pageInfo").textContent = jobs.length
      ? `${start + 1}–${Math.min(start + state.pageSize, jobs.length)} von ${jobs.length}`
      : "0 Einträge";
    $("#previousPageButton").disabled = state.page <= 1;
    $("#nextPageButton").disabled = state.page >= pageCount;
    pageJobs.forEach((job) => {
      const meters = metersOf(job),
        row = document.createElement("tr"),
        selectCell = document.createElement("td"),
        checkbox = document.createElement("input"),
        fileCell = document.createElement("td"),
        fileWrap = document.createElement("div"),
        image = document.createElement("img"),
        filename = document.createElement("span"),
        meterCell = document.createElement("td"),
        readingCell = document.createElement("td"),
        timeCell = document.createElement("td"),
        statusCell = document.createElement("td"),
        actionCell = document.createElement("td"),
        action = document.createElement("button");
      row.dataset.jobId = job.id;
      checkbox.type = "checkbox";
      checkbox.checked = state.selected.has(job.id);
      checkbox.setAttribute("aria-label", `${job.filename || "Datensatz"} auswählen`);
      checkbox.addEventListener("change", () => {
        if (checkbox.checked && state.selected.size >= 1000) {
          checkbox.checked = false;
          el.bulkMessages.replaceChildren();
          message(el.bulkMessages, "Es können höchstens 1.000 Datensätze ausgewählt werden.");
          return;
        }
        checkbox.checked ? state.selected.add(job.id) : state.selected.delete(job.id);
        const filtered = filteredSortedJobs();
        const offset = (state.page - 1) * state.pageSize;
        updateSelectionControls(filtered, filtered.slice(offset, offset + state.pageSize));
      });
      selectCell.className = "select-column";
      selectCell.append(checkbox);
      image.src = `/api/jobs/${encodeURIComponent(job.id)}/image`;
      image.alt = `Vorschau: ${job.filename || "Zählerfoto"}`;
      image.loading = "lazy";
      image.onerror = () => {
        image.removeAttribute("src");
        image.alt = "Vorschau nicht verfügbar";
      };
      filename.className = "table-filename";
      filename.textContent = job.filename || "Ohne Dateiname";
      filename.title = job.filename || "";
      fileWrap.className = "file-cell";
      fileWrap.append(image, filename);
      fileCell.append(fileWrap);
      appendLines(
        meterCell,
        meters.map((meter) =>
          `${meter.meter_number || "Nummer offen"} · ${meterType(meter.meter_type)}`,
        ),
        "Noch kein Zähler",
      );
      meterCell.className = "line-cell";
      appendLines(readingCell, readingsLines(meters), job.error ? `Fehler: ${job.error}` : "Noch keine Werte");
      readingCell.className = "line-cell";
      const primaryTime = job.captured_at || job.uploaded_at;
      const timeLabel = document.createElement("span");
      timeLabel.textContent = formatDate(primaryTime);
      const timeKind = document.createElement("small");
      timeKind.textContent = job.captured_at ? "Aufnahme" : "Upload";
      timeCell.className = "time-cell";
      timeCell.append(timeLabel, timeKind);
      statusCell.className = "status-cell";
      statusCell.append(
        badge(labels[job.status] || job.status, "status-" + job.status),
        badge(docLabels[job.document_type] || docLabels.unknown, "document-badge"),
      );
      const warnings = allWarnings(job);
      if (warnings.length) {
        const details = document.createElement("details"),
          summary = document.createElement("summary"),
          list = document.createElement("ul");
        summary.textContent = `${warnings.length} Hinweis${warnings.length === 1 ? "" : "e"}`;
        warnings.forEach((warning) => {
          const item = document.createElement("li");
          item.textContent = warning;
          list.append(item);
        });
        details.className = "table-warnings";
        details.append(summary, list);
        statusCell.append(details);
      }
      action.className = "button secondary";
      action.type = "button";
      action.textContent =
        job.status === "failed"
          ? "Fehler ansehen"
          : job.status === "review"
            ? "Prüfen"
            : "Details";
      action.addEventListener("click", () => openEdit(job));
      actionCell.className = "action-cell";
      actionCell.append(action);
      row.append(selectCell, fileCell, meterCell, readingCell, timeCell, statusCell, actionCell);
      el.list.append(row);
    });
    updateSelectionControls(jobs, pageJobs);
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
      const nextJobs = Array.isArray(jobs) ? jobs : [];
      const availableIds = new Set(nextJobs.map((job) => job.id));
      let selectionPruned = false;
      for (const id of state.selected) {
        if (!availableIds.has(id)) {
          state.selected.delete(id);
          selectionPruned = true;
        }
      }
      const signature = JSON.stringify(nextJobs);
      const jobsChanged = signature !== state.jobsSignature;
      state.jobs = nextJobs;
      state.jobsSignature = signature;
      state.settings = settings;
      if (jobsChanged || selectionPruned) renderJobs();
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
  function selectedIds() {
    return Array.from(state.selected).slice(0, 1000);
  }
  function setBulkRunning(running) {
    state.bulkRunning = running;
    renderJobs();
  }
  function showBulkResult(action, result) {
    el.bulkMessages.replaceChildren();
    const processed = Array.isArray(result?.processed) ? result.processed : [];
    const skipped = Array.isArray(result?.skipped) ? result.skipped : [];
    const jobsById = new Map(state.jobs.map((job) => [job.id, job]));
    const actionLabels = {
      retry: "Erneut auslesen",
      now: "Sofortverarbeitung",
      night: "Nachtverarbeitung",
      unconfirm: "Bestätigung aufheben",
      delete: "Löschen",
    };
    message(
      el.bulkMessages,
      `${actionLabels[action]}: ${processed.length} verarbeitet, ${skipped.length} übersprungen.`,
      processed.length > 0,
    );
    if (action === "retry" && processed.length)
      message(
        el.bulkMessages,
        "Erneutes Auslesen behält die bisherige Planung (sofort oder nachts) bei.",
        true,
      );
    if (action === "now" && processed.length && state.settings?.paused)
      message(
        el.bulkMessages,
        "Die Aufträge sind auf sofort gesetzt, die Warteschlange ist aber global pausiert. Hebe die Pause in den Einstellungen auf.",
      );
    skipped.forEach((item) => {
      const job = jobsById.get(item.id);
      message(
        el.bulkMessages,
        `${job?.filename || item.id}: ${item.reason || "nicht verarbeitet"}`,
      );
    });
  }
  async function runBulk(action) {
    const ids = selectedIds();
    if (!ids.length || state.bulkRunning) return;
    if (
      action === "delete" &&
      !confirm(`${ids.length} ausgewählte Datensätze wirklich löschen?`)
    )
      return;
    setBulkRunning(true);
    el.bulkMessages.replaceChildren();
    try {
      const result = await request("/api/jobs/bulk", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, ids }),
      });
      if (action === "delete")
        (result.processed || []).forEach((id) => state.selected.delete(id));
      showBulkResult(action, result);
      await refresh();
    } catch (error) {
      message(el.bulkMessages, `Sammelaktion fehlgeschlagen: ${error.message}`);
    } finally {
      setBulkRunning(false);
    }
  }
  function downloadBlob(blob, filename) {
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = filename;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }
  async function exportSelection() {
    const ids = selectedIds();
    if (!ids.length || state.bulkRunning) return;
    const jobsById = new Map(state.jobs.map((job) => [job.id, job]));
    const unconfirmed = ids.filter(
      (id) => jobsById.get(id)?.status !== "confirmed",
    ).length;
    if (
      unconfirmed &&
      !confirm(
        `${unconfirmed} von ${ids.length} ausgewählten Datensätzen sind nicht bestätigt. Trotzdem exportieren?`,
      )
    )
      return;
    setBulkRunning(true);
    el.bulkMessages.replaceChildren();
    try {
      const response = await fetch("/api/export.csv", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ids, confirmed_only: false }),
      });
      if (!response.ok) {
        let detail = `HTTP ${response.status}`;
        try {
          const payload = await response.json();
          detail = payload.detail || detail;
        } catch (_) {}
        throw new Error(detail);
      }
      downloadBlob(await response.blob(), "zaehlerstaende-auswahl.csv");
      message(el.bulkMessages, `${ids.length} ausgewählte Datensätze exportiert.`, true);
    } catch (error) {
      message(el.bulkMessages, `Export fehlgeschlagen: ${error.message}`);
    } finally {
      setBulkRunning(false);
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
    state.page = 1;
    $("#statusFilters")
      .querySelectorAll("button")
      .forEach((node) => node.classList.toggle("active", node === button));
    renderJobs();
  });
  $("#searchInput").addEventListener("input", (event) => {
    state.search = event.target.value;
    state.page = 1;
    renderJobs();
  });
  $("#sortSelect").addEventListener("change", (event) => {
    state.sort = event.target.value;
    state.page = 1;
    renderJobs();
  });
  $("#pageSizeSelect").addEventListener("change", (event) => {
    state.pageSize = Number(event.target.value);
    state.page = 1;
    renderJobs();
  });
  $("#previousPageButton").addEventListener("click", () => {
    state.page = Math.max(1, state.page - 1);
    renderJobs();
  });
  $("#nextPageButton").addEventListener("click", () => {
    state.page += 1;
    renderJobs();
  });
  $("#selectPageCheckbox").addEventListener("change", (event) => {
    const filtered = filteredSortedJobs();
    const offset = (state.page - 1) * state.pageSize;
    const pageJobs = filtered.slice(offset, offset + state.pageSize);
    if (event.target.checked) {
      for (const job of pageJobs) {
        if (state.selected.size >= 1000) break;
        state.selected.add(job.id);
      }
    } else {
      pageJobs.forEach((job) => state.selected.delete(job.id));
    }
    renderJobs();
  });
  $("#selectFilteredButton").addEventListener("click", () => {
    const jobs = filteredSortedJobs();
    const available = jobs.filter((job) => !state.selected.has(job.id));
    const slots = Math.max(0, 1000 - state.selected.size);
    available.slice(0, slots).forEach((job) => state.selected.add(job.id));
    el.bulkMessages.replaceChildren();
    if (available.length > slots)
      message(
        el.bulkMessages,
        `Maximal 1.000 Datensätze können ausgewählt werden; ${available.length - slots} gefilterte Einträge blieben unausgewählt.`,
      );
    renderJobs();
  });
  $("#clearSelectionButton").addEventListener("click", () => {
    state.selected.clear();
    renderJobs();
  });
  document.querySelectorAll("[data-bulk-action]").forEach((button) =>
    button.addEventListener("click", () => runBulk(button.dataset.bulkAction)),
  );
  $("#exportSelectionButton").addEventListener("click", exportSelection);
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
  $("#exportAllButton").addEventListener("click", () => {
    if (
      confirm(
        "Dieser globale Export enthält auch nicht bestätigte Datensätze. Trotzdem exportieren?",
      )
    )
      window.location.assign("/api/export.csv?confirmed_only=false");
  });
  refresh();
  const timer = window.setInterval(refresh, 10000);
  window.addEventListener("beforeunload", () => clearInterval(timer));
})();
