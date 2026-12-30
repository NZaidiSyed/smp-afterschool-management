const form = document.querySelector("#authForm");
const activation = document.querySelector("#activate");
function selectAccess(firstTime) {
  form.classList.toggle("collapsed", firstTime);
  activation.classList.toggle("collapsed", !firstTime);
  for (const id of ["showLogin", "showSignup"]) {
    const button = document.getElementById(id);
    const selected = (id === "showSignup") === firstTime;
    button.classList.toggle("active", selected);
    button.classList.toggle("ghost", !selected);
    button.setAttribute("aria-pressed", String(selected));
  }
}
document.querySelector("#showLogin").onclick = () => selectAccess(false);
document.querySelector("#showSignup").onclick = document.querySelector("#recover").onclick = () => selectAccess(true);
selectAccess(false);
form.addEventListener("submit", async event => {
  event.preventDefault();
  const button = form.querySelector("button");
  const message = document.querySelector("#message");
  message.textContent = "";
  button.disabled = true;
  try {
    const res = await fetch("/api/login", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify(Object.fromEntries(new FormData(form)))
    });
    if (res.ok) return location.replace("/");
    message.textContent = res.status === 429 ? "Too many attempts. Try again in ten minutes." :
      "Sign-in failed. Check your account details and code.";
  } catch {
    message.textContent = "Unable to contact your centre. Please try again.";
  } finally {
    form.reset();
    button.disabled = false;
  }
});
document.querySelector("#activate").addEventListener("submit",async event=>{
  event.preventDefault();
  const panel=event.currentTarget;
  const output=panel.querySelector('[role="status"]');
  const submit=panel.querySelector("button");
  submit.disabled=true;
  try {
    const response=await fetch("/api/activate",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify(Object.fromEntries(new FormData(panel)))});
    output.textContent=response.ok?"Password set. Choose Already Have an Account to sign in.":"Check your code or request a new one.";
  } catch {
    output.textContent="Could not reach your centre. Please try again.";
  } finally {
    submit.disabled=false;
    panel.reset();
  }
});
