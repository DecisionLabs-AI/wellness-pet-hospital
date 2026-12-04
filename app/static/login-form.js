// Show/hide password toggle on the login page (UI only; the form posts exactly as before).
const reveal = document.querySelector('.login-reveal');
const secret = document.querySelector('input[name="password"]');
if (reveal && secret) reveal.addEventListener('click', () => {
  const show = secret.type === 'password';
  secret.type = show ? 'text' : 'password';
  const label = show ? 'Hide password' : 'Show password';
  reveal.setAttribute('aria-pressed', String(show));
  reveal.setAttribute('aria-label', label);
  reveal.title = label;
  secret.focus();
});
