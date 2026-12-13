// Adds "Create a demo account" to Chainlit's login page, and a note after signing up (Step 9b).
(function () {
  function addLink() {
    if (!location.pathname.endsWith("/login")) return;
    const form = document.querySelector("form");
    if (!form || document.getElementById("ka-signup-link")) return;
    const box = document.createElement("div");
    box.id = "ka-signup-link";
    box.style.cssText = "margin-top:16px;text-align:center;font-size:14px;";
    if (new URLSearchParams(location.search).get("signed_up")) {
      const note = document.createElement("p");
      note.textContent = "Your account was created. Log in with your new username and password.";
      note.style.cssText = "color:#1a7f37;font-weight:600;margin-bottom:8px;";
      box.appendChild(note);
    }
    const link = document.createElement("a");
    link.href = "/signup";
    link.textContent = "No account? Create a demo account (invite code needed)";
    link.style.cssText = "text-decoration:underline;";
    box.appendChild(link);
    form.parentElement.appendChild(box);
  }
  new MutationObserver(addLink).observe(document.documentElement, { childList: true, subtree: true });
  addLink();
})();
