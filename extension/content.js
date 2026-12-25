// Executed in Chrome's isolated world on one explicitly selected, mapped company page.
// The packet contains only fields mapped for this site. No credential or token enters the page.
function fillCompany(packet) {
  const manual = "Check this form manually. No submission was requested.";
  const challenge = "Verification or a site safeguard detected. Stop and check the page.";
  function guard() {
    if (location.href !== packet.url || location.protocol !== "https:" ||
        /(^|\.)(linkedin|naukri|lnkd|naukriindia)\./i.test(location.hostname)) {
      throw new Error(manual);
    }
    const words = /captcha|\botp\b|one[- ]time (pass|code)|verification code|two[- ](factor|step)|verify (your|you|that)|security check|are you (a )?(human|robot)|access denied|unusual traffic|too many requests|already applied/i;
    const markers = /captcha|turnstile|challenge-platform|one-time-code|otp|verification[-_ ]?code|security[-_ ]?code/i;
    if (words.test(document.title + " " + document.body.innerText) ||
        document.querySelector("[data-sitekey],iframe,dialog[open]") ||
        [...document.querySelectorAll("input,textarea,script[src],[class],[id]")].some(
          el => [el.id, el.className, el.name, el.src, el.autocomplete, el.title, el.placeholder]
            .some(value => markers.test(value)))) {
      throw new Error(challenge);
    }
  }
  function unique(root, selector) {
    const elements = root.querySelectorAll(selector);
    if (elements.length !== 1) throw new Error(manual);
    return elements[0];
  }
  try {
    guard();
    const form = unique(document, packet.form_selector);
    if (!(form instanceof HTMLFormElement) || form.method !== "post" ||
        form.enctype !== "multipart/form-data" || form.noValidate ||
        new URL(form.action).origin !== location.origin || !["", "_self"].includes(form.target) ||
        form.querySelector("[contenteditable]")) return manual;
    const inputs = Object.entries(packet.fields).map(([sel, value]) => [unique(form, sel), value]);
    const resume = unique(form, packet.resume_selector);
    const controls = [resume, ...inputs.map(([el]) => el)];
    if (resume.type !== "file" || new Set(controls).size !== controls.length ||
        controls.some(el => el.form !== form || !el.name || el.disabled || el.readOnly ||
          !el.checkVisibility({visibilityProperty: true, opacityProperty: true})) ||
        Array.from(form.elements).some(el =>
          !["hidden", "submit", "button", "reset", "fieldset"].includes(el.type) && !controls.includes(el)) ||
        inputs.some(([el]) => !["select-one", "text", "textarea", "email", "url", "number", "tel"].includes(el.type))) {
      return manual;
    }
    function change(el) {
      el.dispatchEvent(new Event("input", {bubbles: true}));
      guard();
      el.dispatchEvent(new Event("change", {bubbles: true}));
      guard();
    }
    for (const [el, value] of inputs) {
      guard();
      if (!el.isConnected || el.form !== form) return manual;
      el.value = value;
      change(el);
      if (el.value !== value || !el.validity.valid) return manual;
    }
    guard();
    if (!resume.isConnected || resume.form !== form) return manual;
    const bytes = Uint8Array.from(atob(packet.resume_base64), c => c.charCodeAt(0));
    const transfer = new DataTransfer();
    transfer.items.add(new File([bytes], packet.resume_filename, {
      type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    }));
    resume.files = transfer.files;
    change(resume);
    if (!form.checkValidity() || !resume.files.length || !resume.files[0].size) return manual;
    return "Prepared. Check every answer and the attachment before you submit.";
  } catch (error) {
    return error.message === challenge ? challenge : manual;
  }
}
