const username = document.querySelector('input[name="username"]');
const password = document.querySelector('input[name="password"]');
const roleCards = document.querySelectorAll('[data-demo-user]');

function syncRoleCards() {
  roleCards.forEach(card => card.setAttribute('aria-pressed', String(card.dataset.demoUser === username.value)));
}

roleCards.forEach(card => card.addEventListener('click', () => {
  if (card.dataset.demoPassword) password.value = card.dataset.demoPassword;
  else if (username.value !== card.dataset.demoUser) password.value = '';
  username.value = card.dataset.demoUser;
  syncRoleCards();
  if (card.dataset.demoPassword) password.form.querySelector('button[type="submit"]').focus();
  else password.focus();
}));
username.addEventListener('input', syncRoleCards);
