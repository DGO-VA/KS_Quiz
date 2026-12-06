(function () {
  const stage = document.querySelector("#stage");
  if (!stage || !stage.dataset.state) return;
  const letters = "АБВГДЕЖЗИКЛМНОПРСТУФХЦЧШЩЭЮЯ";
  let signature = "";
  let offset = 0;
  let deadline = null;

  function secondsLeft() {
    if (!deadline) return null;
    return Math.max(0, Math.ceil((deadline - (Date.now() + offset)) / 1000));
  }

  function clockText() {
    const seconds = secondsLeft();
    if (seconds === null) return "";
    return String(Math.floor(seconds / 60)).padStart(2, "0") + ":" + String(seconds % 60).padStart(2, "0");
  }

  function paintClock() {
    const node = stage.querySelector("[data-clock-out]");
    if (!node || secondsLeft() === null) return;
    node.textContent = clockText();
    const seconds = secondsLeft();
    node.classList.toggle("clock-low", seconds > 0 && seconds <= 30);
  }

  function render(data) {
    const server = Date.parse(data.server_now || "");
    if (!Number.isNaN(server)) offset = server - Date.now();
    deadline = data.deadline ? Date.parse(data.deadline) : null;
    const sign = JSON.stringify([
      data.phase,
      data.section_id,
      data.focus_question_id,
      (data.questions || []).map((question) => question.id),
    ]);
    if (sign !== signature) {
      signature = sign;
      stage.replaceChildren();
      const eyebrow = document.createElement("p");
      eyebrow.className = "eyebrow";
      eyebrow.textContent = data.title || "";
      stage.appendChild(eyebrow);
      if (data.phase === "wait" || data.phase === "closed" || data.phase === "done") {
        const title = document.createElement("h1");
        title.textContent = data.phase === "done" ? "Время вышло" : data.phase === "closed" ? "Проведение завершено" : "Скоро начало";
        stage.appendChild(title);
        if (data.description && data.phase === "wait") {
          const text = document.createElement("p");
          text.className = "lead";
          text.textContent = data.description;
          stage.appendChild(text);
        }
      } else {
        const bar = document.createElement("div");
        bar.className = "timerbar";
        const label = document.createElement("strong");
        const index = Number.isInteger(data.section_index) ? data.section_index + 1 : 1;
        label.textContent = (data.section_title || "Раздел") + " · " + index + " из " + data.section_count;
        const time = document.createElement("div");
        time.className = "clock clock-huge";
        time.dataset.clockOut = "1";
        time.textContent = data.deadline ? clockText() : "свой темп";
        bar.append(label, time);
        stage.appendChild(bar);
        (data.questions || []).forEach((question) => {
          const article = document.createElement("article");
          article.className = "block";
          if (question.prompt) {
            const heading = document.createElement("h2");
            heading.textContent = question.prompt;
            article.appendChild(heading);
          }
          (question.media || []).forEach((media) => {
            const node = document.createElement(media.kind === "image" ? "img" : media.kind === "audio" ? "audio" : "video");
            node.src = media.url;
            if (media.kind === "image") node.alt = "";
            else node.controls = true;
            node.className = "shot";
            article.appendChild(node);
          });
          (question.choices || []).forEach((choice, index) => {
            const line = document.createElement("p");
            line.className = "choice-line";
            line.textContent = (letters[index] || String(index + 1)) + ". " + choice.text;
            article.appendChild(line);
          });
          stage.appendChild(article);
        });
      }
    }
    paintClock();
  }

  async function load() {
    try {
      const response = await fetch(stage.dataset.state, { headers: { Accept: "application/json" } });
      if (!response.ok) return;
      render(await response.json());
    } catch (error) {
      return;
    }
  }

  load();
  setInterval(load, 1000);
})();
