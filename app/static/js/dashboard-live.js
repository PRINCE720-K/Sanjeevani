
(() => {
    "use strict";

    const REFRESH_INTERVAL = 10000;

    let lastInteraction = Date.now();

    // Track recent user activity.
    ["click", "keydown", "input", "change"].forEach(eventName => {
        document.addEventListener(eventName, () => {
            lastInteraction = Date.now();
        }, { passive: true });
    });

    function canRefresh() {
        // Refresh only visible dashboard tabs.
        if (document.visibilityState !== "visible") {
            return false;
        }

        // Avoid refresh while user is interacting.
        if (Date.now() - lastInteraction < 15000) {
            return false;
        }

        // Do not refresh while a modal is open.
        if (document.querySelector(".modal.show")) {
            return false;
        }

        // Avoid interrupting form editing.
        const active = document.activeElement;

        if (
            active &&
            active.matches(
                "input, textarea, select, [contenteditable='true']"
            )
        ) {
            return false;
        }

        return true;
    }

    setInterval(() => {
        if (canRefresh()) {
            window.location.reload();
        }
    }, REFRESH_INTERVAL);
})();
