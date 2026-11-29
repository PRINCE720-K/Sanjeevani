
(function () {
    "use strict";

    const nativeAlert = window.alert.bind(window);
    const nativeConfirm = window.confirm.bind(window);
    const nativePrompt = window.prompt.bind(window);

    function isReady() {
        return typeof Swal !== "undefined";
    }

    // Global custom alert
    window.lifeLinkAlert = async function (message, type = "info") {
        if (!isReady()) {
            nativeAlert(String(message));
            return;
        }

        await Swal.fire({
            title: "LifeLink",
            text: String(message),
            icon: type,
            confirmButtonText: "OK",
            confirmButtonColor: "#198754",
            allowOutsideClick: false
        });
    };

    // Global custom confirmation
    window.lifeLinkConfirm = async function (message) {
        if (!isReady()) {
            return nativeConfirm(String(message));
        }

        const result = await Swal.fire({
            title: "Please Confirm",
            text: String(message),
            icon: "question",
            showCancelButton: true,
            confirmButtonText: "Yes, Continue",
            cancelButtonText: "Cancel",
            confirmButtonColor: "#198754",
            cancelButtonColor: "#6c757d",
            reverseButtons: true,
            allowOutsideClick: false
        });

        return result.isConfirmed;
    };

    // Global custom prompt
    window.lifeLinkPrompt = async function (message, defaultValue = "") {
        if (!isReady()) {
            return nativePrompt(String(message), defaultValue);
        }

        const result = await Swal.fire({
            title: "संजीवनी",
            text: String(message),
            input: "text",
            inputValue: defaultValue,
            showCancelButton: true,
            confirmButtonColor: "#198754",
            confirmButtonText: "Submit"
        });

        return result.isConfirmed ? result.value : null;
    };

    // Optional automatic replacement for simple alerts.
    window.alert = function (message) {
        void window.lifeLinkAlert(message);
    };

})();
