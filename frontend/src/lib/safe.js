// Links come from our API (licence and source URLs). Only ever render web links.
export const safeUrl = (url) => (typeof url === "string" && /^https?:\/\//i.test(url) ? url : null);
