(() => {
    "use strict";

    const STORAGE_KEY =
        "magicscore.analytics_consent.v1";

    const banner =
        document.querySelector(
            "[data-analytics-consent]"
        );

    const settingsButton =
        document.querySelector(
            "[data-analytics-settings]"
        );

    const acceptButton =
        document.querySelector(
            "[data-analytics-accept]"
        );

    const denyButton =
        document.querySelector(
            "[data-analytics-deny]"
        );

    const measurementId =
        window.MAGICSCORE_GA_ID || "";

    if (!measurementId) {
        return;
    }


    window.dataLayer =
        window.dataLayer || [];

    window.gtag = function () {
        window.dataLayer.push(
            arguments
        );
    };


    // Consent Mode defaults.
    window.gtag(
        "consent",
        "default",
        {
            analytics_storage: "denied",
            ad_storage: "denied",
            ad_user_data: "denied",
            ad_personalization: "denied",
            security_storage: "granted",
            wait_for_update: 500,
        }
    );


    let analyticsLoaded = false;


    function loadAnalytics() {
        if (analyticsLoaded) {
            return;
        }

        analyticsLoaded = true;

        window.gtag(
            "consent",
            "update",
            {
                analytics_storage:
                    "granted",

                ad_storage:
                    "denied",

                ad_user_data:
                    "denied",

                ad_personalization:
                    "denied",
            }
        );

        const script =
            document.createElement(
                "script"
            );

        script.async = true;

        script.src =
            "https://www.googletagmanager.com/" +
            "gtag/js?id=" +
            encodeURIComponent(
                measurementId
            );

        document.head.appendChild(
            script
        );

        window.gtag(
            "js",
            new Date()
        );

        window.gtag(
            "config",
            measurementId,
            {
                send_page_view: true,

                allow_google_signals:
                    false,

                allow_ad_personalization_signals:
                    false,
            }
        );
    }


    function showBanner() {
        if (banner) {
            banner.hidden = false;
        }
    }


    function hideBanner() {
        if (banner) {
            banner.hidden = true;
        }
    }


    function showSettings() {
        if (settingsButton) {
            settingsButton.hidden =
                false;
        }
    }


    function storeChoice(value) {
        try {
            localStorage.setItem(
                STORAGE_KEY,
                value
            );
        } catch (_) {
            // Browser may block storage.
        }
    }


    function readChoice() {
        try {
            return localStorage.getItem(
                STORAGE_KEY
            );
        } catch (_) {
            return null;
        }
    }


    function grant() {
        storeChoice("granted");
        hideBanner();
        showSettings();
        loadAnalytics();
    }


    function deny() {
        storeChoice("denied");

        window.gtag(
            "consent",
            "update",
            {
                analytics_storage:
                    "denied",

                ad_storage:
                    "denied",

                ad_user_data:
                    "denied",

                ad_personalization:
                    "denied",
            }
        );

        hideBanner();
        showSettings();
    }


    if (acceptButton) {
        acceptButton.addEventListener(
            "click",
            grant
        );
    }


    if (denyButton) {
        denyButton.addEventListener(
            "click",
            deny
        );
    }


    if (settingsButton) {
        settingsButton.addEventListener(
            "click",
            () => {
                showBanner();
            }
        );
    }


    const choice = readChoice();

    if (choice === "granted") {
        showSettings();
        loadAnalytics();
    } else if (choice === "denied") {
        showSettings();
    } else {
        showBanner();
    }


    /*
     * Public product analytics helper.
     *
     * Future UI code can use:
     *
     * window.magicscoreTrack(
     *     "favorite_add",
     *     {team_id: 123}
     * );
     *
     * Never send email, username,
     * Telegram ID or other PII here.
     */
    window.magicscoreTrack =
        function (
            eventName,
            parameters = {}
        ) {
            if (
                readChoice()
                !== "granted"
            ) {
                return;
            }

            window.gtag(
                "event",
                eventName,
                parameters
            );
        };
})();
