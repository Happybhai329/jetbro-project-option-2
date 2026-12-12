(function () {
  "use strict";

  // Show the limit of the selected order next to the quantity input.
  // This is a hint only. The backend decides every limit.
  document.querySelectorAll(".js-action-form").forEach(function (form) {
    var select = form.querySelector("select[name='order_no']");
    var hint = form.querySelector("[data-max-hint]");
    if (!select || !hint) return;
    var update = function () {
      var option = select.options[select.selectedIndex];
      var max = option ? option.getAttribute("data-max") : null;
      if (max === null) return;
      hint.textContent = "Order limit for this action: " + max + " units. The server checks the real balance.";
    };
    select.addEventListener("change", update);
    update();
  });

  // Confirm destructive or quantity-changing submissions.
  document.querySelectorAll("form.js-confirm").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      var message = form.getAttribute("data-confirm") || "Continue?";
      if (!window.confirm(message)) event.preventDefault();
    });
  });

  // Show that a form is sending, and stop a double click from sending twice.
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (event.defaultPrevented) return;
      var button = form.querySelector("button[type='submit']");
      if (!button) return;
      button.setAttribute("aria-busy", "true");
      button.textContent = "Working…";
      window.setTimeout(function () {
        // A browser confirmation may have cancelled the submission.
        if (event.defaultPrevented) {
          button.removeAttribute("aria-busy");
        }
      }, 0);
      form.querySelectorAll("button[type='submit']").forEach(function (other) {
        if (other !== button) other.disabled = true;
      });
    });
  });
})();
