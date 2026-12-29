// Keep the bearer token out of HTTP request URLs, analytics and referrers.
(() => {
  const token = location.hash.slice(1);
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const host = document.querySelector('[data-review]');

  function show(markup) {
    const fragment = new DOMParser().parseFromString(markup, 'text/html');
    const article = fragment.querySelector('article');
    if (!article) throw new Error();
    article.querySelector('[data-pdf] input[name="token"]').value = token;
    article.querySelector('[data-sign]')?.addEventListener('submit', sign);
    document.documentElement.lang = article.lang;
    host.replaceChildren(article);
    article.querySelector('h1[tabindex]')?.focus();
  }

  function request(path, data) {
    data.set('token', token);
    return fetch('/shared/quote' + path, {
      method: 'POST', mode: 'same-origin', redirect: 'error',
      body: new URLSearchParams(data), headers: {'X-CSRFToken': csrf},
    });
  }

  async function sign(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const button = form.querySelector('button');
    if (button.disabled) return;
    const problem = form.querySelector('[data-problem]');
    button.disabled = true;
    problem.hidden = true;
    try {
      const result = await request('/sign', new FormData(form));
      if (result.ok) return show(await result.text());
      if (result.status === 422) {
        problem.textContent = (await result.json()).error;
        problem.hidden = false;
        button.disabled = false;
        return;
      }
    } catch {}
    // The server might already have accepted. Refresh before another attempt.
    problem.textContent = problem.dataset.error;
    problem.hidden = false;
  }

  async function load() {
    try {
      if (/^[\w-]{43}$/.test(token)) {
        const result = await request('', new FormData());
        if (result.ok) return show(await result.text());
      }
    } catch {}
    host.replaceChildren();
    document.getElementById('review-error').hidden = false;
  }
  window.addEventListener('hashchange', () => location.reload());
  load();
})();
