(function () {
  const nodes = [...document.querySelectorAll("[data-clock]")];
  if (!nodes.length) return;
  const node = document.querySelector("[data-clock][data-sync]") || nodes[0];
  let offset = 0;
  const initialServer = Date.parse(node.dataset.serverNow || "");
  if (!Number.isNaN(initialServer)) offset = initialServer - Date.now();

  function paint(item) {
    if (!item.dataset.deadline) return;
    const end = Date.parse(item.dataset.deadline);
    if (Number.isNaN(end)) return;
    const seconds = Math.max(0, Math.ceil((end - (Date.now() + offset)) / 1000));
    const minutes = Math.floor(seconds / 60);
    const rest = seconds % 60;
    item.textContent = String(minutes).padStart(2, "0") + ":" + String(rest).padStart(2, "0");
    item.classList.toggle("clock-low", seconds > 0 && seconds <= 30);
  }

  function render() {
    nodes.forEach(paint);
  }

  render();
  setInterval(render, 250);
  if (!node.dataset.sync) return;

  async function sync() {
    try {
      const response = await fetch(node.dataset.sync, { headers: { Accept: "application/json" } });
      if (!response.ok) return;
      const data = await response.json();
      const server = Date.parse(data.server_now || "");
      if (!Number.isNaN(server)) offset = server - Date.now();
      if (data.deadline) node.dataset.deadline = data.deadline;
      const exam = document.querySelector("[data-exam-clock]");
      if (exam && data.exam_deadline) exam.dataset.deadline = data.exam_deadline;
      const phase = data.phase || "";
      const mark = data.mark || "";
      const sectionId = data.section_id || "";
      const markChanged = mark ? mark !== (node.dataset.mark || "") : false;
      const changed = phase !== (node.dataset.phase || "") || markChanged || (!mark && phase === "section" && sectionId !== (node.dataset.sectionId || ""));
      if (!changed) return;
      if (window.ksRecording) {
        window.ksReloadWhenFree = true;
        return;
      }
      location.reload();
    } catch (error) {
      node.classList.add("clock-offline");
    }
  }

  setInterval(sync, 1000);
})();
