(function () {
    "use strict";

    const STORAGE_KEY = "magicscore.collapsedLeagues.web1";

    function readCollapsed() {
        try {
            const value = window.localStorage.getItem(STORAGE_KEY);
            return value === null ? null : new Set(JSON.parse(value).map(String));
        } catch (error) {
            return null;
        }
    }

    function writeCollapsed(collapsed) {
        try {
            window.localStorage.setItem(STORAGE_KEY, JSON.stringify(Array.from(collapsed)));
        } catch (error) {
            // Collapse still works when storage is unavailable.
        }
    }

    function init() {
        const sections = Array.from(document.querySelectorAll("[data-league-section]"));
        if (!sections.length) return;

        const stored = readCollapsed();
        const collapsed = stored || new Set(
            sections
                .filter((section) => section.classList.contains("is-collapsed"))
                .map((section) => String(section.dataset.tournamentId))
        );

        function render(section) {
            const id = String(section.dataset.tournamentId);
            const isCollapsed = collapsed.has(id);
            const button = section.querySelector("[data-league-toggle]");
            const content = document.getElementById(button.getAttribute("aria-controls"));

            section.classList.toggle("is-collapsed", isCollapsed);
            button.setAttribute("aria-expanded", String(!isCollapsed));
            if (content) content.hidden = isCollapsed;
        }

        sections.forEach((section) => {
            const button = section.querySelector("[data-league-toggle]");
            if (!button) return;

            render(section);
            button.addEventListener("click", () => {
                const id = String(section.dataset.tournamentId);
                if (collapsed.has(id)) collapsed.delete(id);
                else collapsed.add(id);
                writeCollapsed(collapsed);
                render(section);
            });
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init, { once: true });
    } else {
        init();
    }
})();
