// Loaded only by the loopback UAT server. Personas are synthetic, not real logins.
window.organizationTrial = (() => {
  const profile = sessionStorage.getItem("uat.profile") || "alex";
  let selected;
  let token;
  const storageKey = key => ["uat", profile, selected.id, key].join(".");
  function select(label, choices, current, change) {
    const field = document.createElement("label");
    field.append(label);
    const picker = document.createElement("select");
    for (const [value, name] of choices) picker.add(new Option(name, value));
    picker.value = current;
    picker.disabled = choices.length < 2;
    picker.onchange = () => {
      change(picker.value);
      location.replace("/");
    };
    field.append(picker);
    return field;
  }
  function setup(config) {
    const choices = config.organizations;
    selected = choices.find(c => c.id === sessionStorage.getItem("uat.org")) || choices[0];
    token = config.token;
    const bar = document.createElement("section");
    bar.id = "orgTrial";
    const css = document.createElement("style");
    css.textContent = `
      #orgTrial {display:flex; flex-wrap:wrap; align-items:center; gap:12px 24px;
        background:#113944; padding:12px clamp(18px,4vw,48px); color:white; font-size:14px}
      #orgTrial strong {margin-right:auto; letter-spacing:.03em; color:#a5f3df}
      #orgTrial label {display:flex; align-items:center; gap:10px; color:white}
      #orgTrial select {width:auto; min-height:34px; padding:5px 10px; color:#14333a;
        border:0; border-radius:6px; background:white; opacity:1}
      #switchModule, [data-tab="attendance"], [data-tab="student-barcodes"],
      [data-tab="presence"], [data-tab="batch"], [data-tab="reconciliation"],
      [data-tab="centre-setup"], #orgTrial.restricted ~ * [data-tab="settings"]
      {display:none!important}
    `;
    document.head.append(css);
    document.body.prepend(bar);
    const badge = document.createElement("strong");
    badge.textContent = "UAT  /  Fictional data only";
    bar.append(badge, select("Test user", Object.entries(config.profiles), profile, value => {
      sessionStorage.setItem("uat.profile", value);
      sessionStorage.removeItem("uat.org");
    }));
    if (!selected) throw new Error("No active organization. Select another test user.");
    bar.classList.toggle("restricted", selected.role !== "Owner");
    bar.append(select("Organization", choices.map(c => [c.id, c.name]), selected.id,
      value => sessionStorage.setItem("uat.org", value)), selected.role);
    document.title = selected.name + " | SMP UAT";
    document.querySelectorAll('a[href^="/api/export"]').forEach(link => {
      link.onclick = async event => {
        event.preventDefault();
        const result = await fetch(link.href, {headers: headers()});
        if (!result.ok) return alert("Export unavailable for this membership.");
        const download = document.createElement("a");
        download.href = URL.createObjectURL(await result.blob());
        download.download = selected.id + "-roster.csv";
        download.click();
        setTimeout(() => URL.revokeObjectURL(download.href), 1000);
      };
    });
  }
  function headers() {
    return {"X-Organization-Id": selected.id, Authorization: "Bearer " + token};
  }
  return {profile, setup, headers, storage: {
    getItem: key => localStorage.getItem(storageKey(key)),
    setItem: (key, value) => localStorage.setItem(storageKey(key), value),
    removeItem: key => localStorage.removeItem(storageKey(key))
  }};
})();
