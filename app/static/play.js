(function () {
  const form = document.querySelector("[data-play-form]");
  const status = document.querySelector("[data-save-status]");
  const csrf = document.querySelector("meta[name=csrf]");

  function headers() {
    return {
      "X-Requested-With": "fetch",
      "X-CSRF-Token": csrf ? csrf.content : "",
      Accept: "application/json",
    };
  }

  if (form) {
    form.addEventListener("change", () => {
      if (status) status.textContent = "Сохраняю…";
      window.clearTimeout(form._saveTimer);
      form._saveTimer = window.setTimeout(() => send("save"), 350);
    });
    form.addEventListener("submit", (event) => {
      const submitter = event.submitter;
      const action = submitter ? submitter.value : "save";
      if (submitter && submitter.dataset.confirm && !confirm(submitter.dataset.confirm)) {
        event.preventDefault();
        return;
      }
      if (!window.fetch || action === "leave") return;
      event.preventDefault();
      send(action);
    });
  }

  async function send(action) {
    const body = new FormData(form);
    body.set("action", action);
    try {
      const response = await fetch(form.getAttribute("action"), { method: "POST", body, headers: headers() });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        if (status) status.textContent = data.error || "Не сохранилось";
        return;
      }
      if (data.next) {
        location.href = data.next;
        return;
      }
      if (action === "finish") {
        location.reload();
        return;
      }
      if (status) status.textContent = "Сохранено";
    } catch (error) {
      if (status) status.textContent = "Нет связи, нажмите «Сохранить»";
    }
  }

  document.querySelectorAll("[data-task-switch]").forEach((box) => {
    const panels = [...document.querySelectorAll("[data-task-panel]")];
    const key = "ks-task-" + (box.dataset.key || "");
    function show(index) {
      panels.forEach((panel, item) => {
        panel.hidden = item !== index;
      });
      box.querySelectorAll("[data-task]").forEach((button, item) => {
        button.classList.toggle("is-on", item === index);
      });
      try {
        sessionStorage.setItem(key, String(index));
      } catch (error) {
        /* private mode */
      }
    }
    let index = 0;
    try {
      index = Number(sessionStorage.getItem(key) || 0);
    } catch (error) {
      index = 0;
    }
    if (!Number.isFinite(index) || index < 0 || index >= panels.length) index = 0;
    show(index);
    box.addEventListener("click", (event) => {
      const button = event.target.closest("[data-task]");
      if (!button) return;
      show(Number(button.dataset.task));
    });
  });

  document.querySelectorAll("[data-exam-audio]").forEach((audio) => {
    const start = () => audio.play().catch(() => {});
    start();
    audio.addEventListener("pause", () => {
      if (!audio.ended) start();
    });
  });
  document.querySelectorAll("[data-exam-play]").forEach((button) => {
    button.addEventListener("click", () => {
      const audio = button.parentElement.querySelector("[data-exam-audio]");
      if (audio) audio.play().catch(() => {});
    });
  });

  document.querySelectorAll("[data-recorder]").forEach((box) => {
    const limit = Number(box.dataset.limit || 60);
    const uploadUrl = box.dataset.upload;
    const start = box.querySelector("[data-rec]");
    const stop = box.querySelector("[data-stop]");
    const label = box.querySelector("[data-rec-status]");
    const preview = box.querySelector("[data-preview]");
    let recorder = null;
    let chunks = [];
    let tick = null;
    let startedAt = 0;

    if (!window.isSecureContext || !navigator.mediaDevices || typeof MediaRecorder === "undefined") {
      if (label) label.textContent = "Микрофон доступен на localhost или по https, в современном браузере.";
      if (start) start.disabled = true;
      return;
    }

    start.addEventListener("click", async () => {
      let stream;
      try {
        stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      } catch (error) {
        if (label) label.textContent = "Нет доступа к микрофону.";
        return;
      }
      const types = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"];
      const mime = types.find((item) => MediaRecorder.isTypeSupported(item)) || "";
      recorder = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
      chunks = [];
      recorder.ondataavailable = (event) => {
        if (event.data.size) chunks.push(event.data);
      };
      recorder.onstop = async () => {
        stream.getTracks().forEach((track) => track.stop());
        window.ksRecording = false;
        const blob = new Blob(chunks, { type: recorder.mimeType || "audio/webm" });
        const body = new FormData();
        const ext = (recorder.mimeType || "").includes("mp4") ? "m4a" : "webm";
        body.append("audio", blob, "answer." + ext);
        if (label) label.textContent = "Отправляю запись…";
        const response = await fetch(uploadUrl, { method: "POST", body, headers: headers() });
        if (!response.ok) {
          if (label) label.textContent = "Запись не принята";
        } else if (preview) {
          preview.src = URL.createObjectURL(blob);
          preview.hidden = false;
          if (label) label.textContent = "Запись сохранена";
        }
        if (window.ksReloadWhenFree) location.reload();
      };
      recorder.start();
      window.ksRecording = true;
      startedAt = Date.now();
      start.hidden = true;
      stop.hidden = false;
      tick = window.setInterval(() => {
        const gone = Math.floor((Date.now() - startedAt) / 1000);
        if (label) label.textContent = gone + " / " + limit + " с";
        if (gone >= limit) stop.click();
      }, 250);
    });

    stop.addEventListener("click", () => {
      window.clearInterval(tick);
      if (recorder && recorder.state !== "inactive") recorder.stop();
      start.hidden = false;
      stop.hidden = true;
    });

    if (box.dataset.auto === "1" && limit > 0) {
      start.click();
    }
  });
})();
