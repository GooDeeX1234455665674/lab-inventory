const sessions = document.querySelector("[data-server-now]");
const timers = document.querySelectorAll("[data-deadline]");

if (sessions && timers.length) {
    const serverTime = Date.parse(sessions.dataset.serverNow);
    const initialTick = performance.now();

    function updateTimers() {
        const now = serverTime + performance.now() - initialTick;
        for (const timer of timers) {
            const remaining = Math.max(0, Math.ceil((Date.parse(timer.dataset.deadline) - now) / 1000));
            const minutes = Math.floor(remaining / 60);
            const seconds = String(remaining % 60).padStart(2, "0");
            timer.textContent = remaining ? "До конца пары " + minutes + ":" + seconds : "Время пары истекло";

            const actions = timer.closest(".session-card").querySelector(".session-actions");
            if (actions) {
                actions.querySelector('[value="regular"]').hidden = remaining > 0;
                actions.querySelector('[value="early"]').hidden = remaining === 0;
            }
        }
    }

    updateTimers();
    window.setInterval(updateTimers, 1000);
}
