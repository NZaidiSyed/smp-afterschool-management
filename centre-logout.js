document.querySelector("#centreLogout").onclick = async () => {
  const response = await fetch("/api/logout", {method:"POST"});
  if (response.ok || response.status === 401) location.replace("/");
  else alert("Sign-out could not be confirmed. Please try again.");
};
