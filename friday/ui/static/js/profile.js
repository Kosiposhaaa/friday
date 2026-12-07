import { $, apiPost, showToast } from './api.js';

export const USER_PROFILE_KEYS = [
  'full_name',
  'phone',
  'email',
  'birth_date',
  'city',
  'address',
  'notes',
];

export function applyUserProfileState(d) {
  const prof = (d && d.user_profile) || {};
  for (const key of USER_PROFILE_KEYS) {
    const el = $(`up_${key}`);
    if (el) el.value = prof[key] || '';
  }
}

export async function saveUserProfile() {
  const payload = {};
  for (const key of USER_PROFILE_KEYS) {
    payload[key] = ($(`up_${key}`)?.value || '').trim();
  }
  const res = await apiPost('/api/user-profile', payload);
  if (res && res.profile) {
    applyUserProfileState({ user_profile: res.profile });
  }
  showToast('Личная карточка сохранена!');
}
