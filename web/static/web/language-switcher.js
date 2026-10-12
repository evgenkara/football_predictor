(() => {
    const switchers = document.querySelectorAll(
        "[data-language-switcher]"
    );

    const closeAll = (except = null) => {
        switchers.forEach((root) => {
            if (root === except) {
                return;
            }

            const toggle = root.querySelector(
                "[data-language-switcher-toggle]"
            );
            const menu = root.querySelector(
                "[data-language-switcher-menu]"
            );

            root.classList.remove("is-open");

            toggle?.setAttribute(
                "aria-expanded",
                "false"
            );

            menu?.setAttribute(
                "aria-hidden",
                "true"
            );
        });
    };

    switchers.forEach((root) => {
        const toggle = root.querySelector(
            "[data-language-switcher-toggle]"
        );
        const menu = root.querySelector(
            "[data-language-switcher-menu]"
        );

        if (!toggle || !menu) {
            return;
        }

        toggle.addEventListener(
            "click",
            (event) => {
                event.stopPropagation();

                const willOpen = (
                    !root.classList.contains(
                        "is-open"
                    )
                );

                closeAll(root);

                root.classList.toggle(
                    "is-open",
                    willOpen
                );

                toggle.setAttribute(
                    "aria-expanded",
                    String(willOpen)
                );

                menu.setAttribute(
                    "aria-hidden",
                    String(!willOpen)
                );
            }
        );
    });

    document.addEventListener(
        "click",
        (event) => {
            if (
                !event.target.closest(
                    "[data-language-switcher]"
                )
            ) {
                closeAll();
            }
        }
    );

    document.addEventListener(
        "keydown",
        (event) => {
            if (event.key === "Escape") {
                closeAll();
            }
        }
    );
})();
