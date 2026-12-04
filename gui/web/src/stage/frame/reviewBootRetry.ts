const template = document.querySelector("template#review-boot-retry");

if (template instanceof HTMLTemplateElement) {
  template.content.querySelector("button")?.addEventListener("click", () => {
    window.location.reload();
  });
  window.setTimeout(
    () => {
      if (template.isConnected) template.replaceWith(template.content);
    },
    Math.max(0, 4000 - performance.now()),
  );
}
