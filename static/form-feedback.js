window.addEventListener("load", () => {
    const invalidField = document.querySelector('.registration-form input[aria-invalid="true"]');
    if (!invalidField) return;

    invalidField.focus({ preventScroll: true });
    invalidField.scrollIntoView({ block: "center" });
}, { once: true });
