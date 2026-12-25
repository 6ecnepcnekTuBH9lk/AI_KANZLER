export function displaySeparators(value: string): string {
  return value.replace(/(^|\s)[\u00b7\u2013\u2014](?=\s|$)/g, "$1-");
}

export function displayMessage(value: string): string {
  return displaySeparators(value)
    .replace(/Наблюдение по Москве/gi, "Дата и время наблюдения")
    .replace(/(?:^|\s+)\(?(?:МСК|по Москве|по московскому времени|московское время)\)?(?=$|[.,!?\s)])/gi, "")
    .replaceAll("\u0451", "е").replaceAll("\u0401", "Е")
    .replace(/(?<=\d)[\u2013\u2014](?=\d)/g, "-");
}
