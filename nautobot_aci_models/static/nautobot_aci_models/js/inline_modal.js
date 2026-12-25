// Puts a record that was created or found in the inline window into the picker that opened it. Nautobot's create pages
// do this with a script of their own, which only looks for pickers in "#nb-create-form".
(() => {
    const messagesUrl = document.currentScript.dataset.messagesUrl;
    const modal = document.getElementById("embedded_action_modal");
    window.nb = window.nb || {};

    const readRecord = (text) => {
        try {
            const record = JSON.parse(text);
            return record?.id ? record : undefined;
        } catch {
            return undefined; // A form with errors, or the results of a search.
        }
    };

    window.nb.embeddedAction = {
        targetFieldName: null,
        handleStart({ targetFieldName }) {
            modal.querySelector(".modal-content").innerHTML =
                '<div class="spinner-border mx-auto my-16"><span class="visually-hidden">Loading...</span></div>';
            this.targetFieldName = targetFieldName;
        },
        handleEnd(event) {
            const record = readRecord(event.detail.serverResponse);
            if (!record) return;
            event.preventDefault();
            const picker = [...document.getElementsByName(this.targetFieldName)].find((item) => !modal.contains(item));
            if (picker) {
                const kept = picker.multiple
                    ? [...picker.selectedOptions].map((option) => ({ text: option.innerText, value: option.value }))
                    : [];
                const text = record[picker.getAttribute("display-field")] || record.display;
                window.nb.select2.setSelect2Value(picker, [...kept, { text, value: record.id }]);
            }
            window.bootstrap.Modal.getInstance(modal).hide();
            window.nb.messages.refreshMessages(messagesUrl);
        },
    };
})();
