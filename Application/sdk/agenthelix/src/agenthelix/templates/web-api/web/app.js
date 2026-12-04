// Relative URLs: the same code works on localhost (helix dev) and on the platform.
document.getElementById("go").addEventListener("click", async () => {
  const name = encodeURIComponent(document.getElementById("name").value);
  const res = await fetch(`api/hello?name=${name}`);
  document.getElementById("out").textContent = JSON.stringify(await res.json(), null, 2);
});
