(() => {
  const formats = {
    datetime: { month: "short", day: "numeric", year: "numeric", hour: "2-digit", minute: "2-digit" },
    short: { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" },
    date: { month: "short", day: "numeric", year: "numeric" },
  };
  for (const el of document.querySelectorAll("time.local-dt[datetime]")) {
    const parsed = new Date(el.getAttribute("datetime"));
    if (Number.isNaN(parsed.getTime())) continue;
    const opts = formats[el.dataset.format] || formats.datetime;
    el.textContent = new Intl.DateTimeFormat(undefined, opts).format(parsed);
  }
})();
