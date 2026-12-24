const form = document.querySelector("form");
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
    output.textContent=response.ok?"Password set. Sign in above.":"Check your code or request a new one.";
  } catch {
    output.textContent="Could not reach your centre. Please try again.";
  } finally {
    submit.disabled=false;
    panel.reset();
  }
});
