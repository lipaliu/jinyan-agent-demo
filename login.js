import { api } from './generation.js';

const form = document.getElementById('login-form');
const message = document.getElementById('login-message');
form.addEventListener('submit', async event => {
  event.preventDefault();
  const button = form.querySelector('button');
  if (button.disabled) return;
  button.disabled = true;
  message.textContent = '';
  try {
    const entries = new FormData(form);
    await api('/api/account/login', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username: entries.get('username').trim(), password: entries.get('password') }),
    });
    location.replace('/');
  } catch (error) {
    message.textContent = error.message;
    message.dataset.error = 'true';
    button.disabled = false;
  }
});
