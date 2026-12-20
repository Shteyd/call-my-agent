// The browser may be on a different OS from the process doing speech inference.
export const localHost = document.documentElement.dataset.host;
export const localAt = localHost === 'Docker' ? 'в Docker' : 'на ' + localHost;
