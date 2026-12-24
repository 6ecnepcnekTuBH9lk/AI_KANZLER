export function displaySeparators(value: string): string {
  return value.replace(/(^|\s)[\u00b7\u2013\u2014](?=\s|$)/g, "$1-");
}

export function displayMessage(value: string): string {
  return displaySeparators(value).replaceAll("\u0451", "е").replaceAll("\u0401", "Е")
    .replace(/(?<=\d)[\u2013\u2014](?=\d)/g, "-");
}
