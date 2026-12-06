(function () {
  document.querySelectorAll("form[data-confirm]").forEach((form) => {
    form.addEventListener("submit", (event) => {
      if (!confirm(form.dataset.confirm)) event.preventDefault();
    });
  });

  document.addEventListener("click", async (event) => {
    const copy = event.target.closest("[data-copy]");
    if (copy) {
      try {
        await navigator.clipboard.writeText(copy.dataset.copy);
        copy.textContent = "Скопировано";
      } catch (error) {
        copy.textContent = "Скопируйте ссылку вручную";
      }
      return;
    }
    if (event.target.closest("[data-print]")) {
      window.print();
      return;
    }
    const remove = event.target.closest("[data-remove]");
    if (remove) {
      const row = remove.closest(".editor-row");
      if (row) row.remove();
      return;
    }
    const setter = event.target.closest("[data-set]");
    if (setter) {
      const row = setter.closest(".editor-row");
      const input = row && row.querySelector("[name=choice_points]");
      if (!input) return;
      input.value = setter.dataset.set === "score" ? (document.querySelector("#score-step").value || "1") : "0";
      return;
    }
    const add = event.target.closest("[data-add]");
    if (add) {
      const template = document.querySelector(add.dataset.add);
      const box = add.parentElement.querySelector("[data-rows]");
      if (template && box) box.appendChild(template.content.cloneNode(true));
    }
  });

  function syncKind() {
    const picked = document.querySelector("input[name=answer_kind]:checked");
    if (!picked) return;
    document.querySelectorAll("[data-kind]").forEach((block) => {
      block.hidden = !block.dataset.kind.split(/\s+/).includes(picked.value);
    });
  }

  document.querySelectorAll("input[name=answer_kind]").forEach((input) => {
    input.addEventListener("change", syncKind);
  });
  syncKind();
})();
