import { $, apiGet, updateRangeFill } from './api.js';
import { initI18n, onLanguageChanged, switchUiLanguage, toggleUiLanguage } from './i18n.js';
import {
  closeCommandPalette,
  closeSidebar,
  getActiveSubTab,
  getActiveTab,
  initNavigation,
  jumpToSetting,
  onSubTabChange,
  onTabChange,
  openCommandPalette,
  showSubTab,
  showTab,
  toggleSidebar,
} from './nav.js';
import { discardChanges, loadState, onStateLoaded, saveSettings, setDirty, syncHealthServicesToIndicators } from './state.js';
import {
  cancelChat,
  clearFeed,
  closeImageLightbox,
  copyCodeBlock,
  decideConfirmGate,
  initChatComposer,
  openImageLightbox,
  pollFeed,
  removeAttachment,
  resetLiveUnread,
  refreshEmptyChatStarters,
  scrollFeedBottom,
  sendChat,
  toggleChatSpeak,
  triggerImagePick,
  triggerRegionCapture,
} from './live.js';
import {
  applyVoiceState,
  cancelVp,
  clearVp,
  downloadGigaam,
  finishVpWizard,
  initVoiceHotkeys,
  pollVp,
  startVpEnroll,
  startVpTest,
  startVpWizard,
  syncTtsEngineUI,
  testVoice,
  triggerVpStep,
} from './voice.js';
import { addPoolKey, applyBrainState, applyProxyPreset, applySmartDnsPreset, delPoolKey, onOpenaiCompatPresetChange, syncLlmProviderUI, syncNetModeUI, testNetworkConnection, testOpenaiCompat, testProvider } from './brain.js';
import { applyUserProfileState, saveUserProfile } from './profile.js';
import {
  addCronJob,
  addMem,
  addRoutineStep,
  applyMemoryState,
  applyRoutineTemplate,
  buildProfileFromInterview,
  cancelSubagent,
  clearRecallUI,
  delCronJob,
  delMem,
  delRoutine,
  delSkill,
  deleteDesktopSceneUI,
  editRoutine,
  generateRoutineDraft,
  moveRoutineStep,
  onEngineerBackendChange,
  onEngineerModelPresetChange,
  onEngineerNetModeChange,
  openRecallUrl,
  removeRoutineStep,
  resetRoutineEditor,
  restoreDesktopSceneUI,
  runCronJob,
  runRoutine,
  saveDesktopSceneUI,
  saveEngineerSettings,
  saveProfile,
  saveRecallSettings,
  saveRoutine,
  saveSkill,
  searchRecallUI,
  testEngineerBackend,
  toggleAutoSkillLearning,
  toggleCronJob,
  toggleProfileInterview,
} from './memory.js';
import {
  addCameoEntry,
  addVipEntry,
  applyTelegramState,
  cancelAyuQr,
  cancelTgCallQr,
  clearTgCallRelay,
  dialTgCall,
  disconnectTgCall,
  hangupTgCall,
  removeAyuAccount,
  removeCameoEntry,
  removeVipEntry,
  renderCameoChips,
  renderVipChips,
  saveAyuAwaySettings,
  saveAyuCameo,
  saveRemoteBot,
  saveTgCallRelay,
  saveTgCallTarget,
  saveTgCreds,
  startAyuQr,
  startTgCallQr,
  startTgMissionCall,
  submitAyuPassword,
  submitTgCallPassword,
  toggleAyuAway,
} from './telegram.js';
import { addImap, applyAppsState, connectGoogle, delImap, installSpicetify, launchYandexDesktopCdp, moveMusicPriority, musicControl, saveGameWatcher, setPrimaryMusic, toggleAutostart } from './apps.js';
import {
  clickInstallMcp,
  installCustomMcp,
  isMcpStoreLoaded,
  loadInstalledMcp,
  quickMcpSearch,
  reconnectMcp,
  searchMcpStore,
  toggleMcp,
  uninstallMcp,
} from './mcp.js';
import { clearLatencyInspector, copyDiagnosticsReport, copyHealthLogs, loadHealth, loadLatencyInspector, reconnectService } from './health.js';
import {
  applyPluginProfile,
  applyPluginsState,
  closeExternalPluginConfig,
  enablePluginFromBanner,
  filterPluginsCategory,
  filterPluginsQuery,
  loadPlugins,
  openExternalPluginConfig,
  openPluginSettings,
  reloadExternalPluginsUI,
  saveExternalPluginConfig,
  togglePluginUI,
} from './plugins.js';
import {
  initAppearance,
  onAppearanceDirty,
  previewRealIsland,
  resetAppearance,
  setAccentColor,
  setIslandAccentColor,
  setIslandPreviewState,
  setThemePreset,
  syncAppearanceFromState,
  updateAppearanceField,
} from './appearance.js';
import {
  applyOnboardingState,
  closeOnboardingWizard,
  obApplyDetectedOllama,
  obApplyProxyPreset,
  obOnCompatPresetChange,
  obCancelVp,
  obCopyExtPath,
  obFinish,
  obFinishAndTry,
  obFinishVp,
  obGoStep,
  obGreetTest,
  obMarkProxyTouched,
  obNextStep,
  obOpenExtensionFolder,
  obPrevStep,
  obPreviewProfile,
  obSelectAudioMode,
  obSyncSttProviderUI,
  obSyncTtsEngineUI,
  obSelectLang,
  obSelectMode,
  obSelectNetMode,
  obSelectProvider,
  obSyncHybridUI,
  obSelectTheme,
  obApplySmartDnsPreset,
  obMarkNetTouched,
  obStartVp,
  obStepVp,
  obTestKey,
  obToggleMicProbe,
  openOnboardingWizard,
} from './onboarding.js';

function _enableDesktopChrome() {
  if (window.pywebview) document.body.classList.add('is-desktop-app');
}
_enableDesktopChrome();
window.addEventListener('pywebviewready', _enableDesktopChrome);

let _winPinned = false;
export function winMinimize() { window.pywebview?.api?.minimize(); }
export function winToggleMax() { window.pywebview?.api?.toggle_maximize(); }
export function winClose() { window.pywebview?.api?.close(); }
export function winStartResize(edge) { window.pywebview?.api?.start_resize(edge); }
export function togglePinWindow() {
  _winPinned = !_winPinned;
  window.pywebview?.api?.set_always_on_top?.(_winPinned);
  const btn = $('btnWinPin');
  if (btn) btn.classList.toggle('pinned', _winPinned);
}

// Expose handlers used by inline HTML attributes & dynamically rendered items
Object.assign(window, {
  winMinimize,
  winToggleMax,
  winClose,
  winStartResize,
  togglePinWindow,
  toggleSidebar,
  closeSidebar,
  openCommandPalette,
  closeCommandPalette,
  updateRangeFill,
  showTab,
  showSubTab,
  jumpToSetting,
  loadState,
  saveSettings,
  discardChanges,
  syncTtsEngineUI,
  testVoice,
  startVpWizard,
  triggerVpStep,
  finishVpWizard,
  startVpEnroll,
  startVpTest,
  cancelVp,
  clearVp,
  downloadGigaam,
  addPoolKey,
  delPoolKey,
  syncLlmProviderUI,
  syncNetModeUI,
  applyProxyPreset,
  applySmartDnsPreset,
  testNetworkConnection,
  onOpenaiCompatPresetChange,
  testOpenaiCompat,
  testProvider,
  saveUserProfile,
  saveProfile,
  toggleProfileInterview,
  buildProfileFromInterview,
  addMem,
  delMem,
  saveSkill,
  toggleAutoSkillLearning,
  delSkill,
  addCronJob,
  toggleCronJob,
  runCronJob,
  delCronJob,
  cancelSubagent,
  saveEngineerSettings,
  testEngineerBackend,
  onEngineerBackendChange,
  onEngineerModelPresetChange,
  onEngineerNetModeChange,
  saveRecallSettings,
  searchRecallUI,
  clearRecallUI,
  openRecallUrl,
  saveDesktopSceneUI,
  restoreDesktopSceneUI,
  deleteDesktopSceneUI,
  runRoutine,
  editRoutine,
  saveRoutine,
  delRoutine,
  addRoutineStep,
  moveRoutineStep,
  removeRoutineStep,
  applyRoutineTemplate,
  generateRoutineDraft,
  resetRoutineEditor,
  addVipEntry,
  removeVipEntry,
  renderVipChips,
  addCameoEntry,
  removeCameoEntry,
  renderCameoChips,
  saveAyuCameo,
  toggleAyuAway,
  saveAyuAwaySettings,
  saveTgCreds,
  startAyuQr,
  submitAyuPassword,
  cancelAyuQr,
  removeAyuAccount,
  saveRemoteBot,
  saveTgCallTarget,
  saveTgCallRelay,
  clearTgCallRelay,
  startTgCallQr,
  submitTgCallPassword,
  cancelTgCallQr,
  dialTgCall,
  startTgMissionCall,
  hangupTgCall,
  disconnectTgCall,
  installSpicetify,
  launchYandexDesktopCdp,
  moveMusicPriority,
  setPrimaryMusic,
  musicControl,
  saveGameWatcher,
  toggleAutostart,
  connectGoogle,
  addImap,
  delImap,
  loadInstalledMcp,
  quickMcpSearch,
  searchMcpStore,
  clickInstallMcp,
  installCustomMcp,
  toggleMcp,
  reconnectMcp,
  uninstallMcp,
  loadHealth,
  loadLatencyInspector,
  clearLatencyInspector,
  reconnectService,
  copyHealthLogs,
  copyDiagnosticsReport,
  toggleChatSpeak,
  sendChat,
  cancelChat,
  decideConfirmGate,
  clearFeed,
  triggerImagePick,
  triggerRegionCapture,
  removeAttachment,
  copyCodeBlock,
  openImageLightbox,
  closeImageLightbox,
  setThemePreset,
  setAccentColor,
  setIslandAccentColor,
  updateAppearanceField,
  setIslandPreviewState,
  previewRealIsland,
  resetAppearance,
  switchUiLanguage,
  toggleUiLanguage,
  loadPlugins,
  filterPluginsCategory,
  filterPluginsQuery,
  togglePluginUI,
  applyPluginProfile,
  openPluginSettings,
  enablePluginFromBanner,
  reloadExternalPluginsUI,
  openExternalPluginConfig,
  closeExternalPluginConfig,
  saveExternalPluginConfig,
  openOnboardingWizard,
  closeOnboardingWizard,
  obSelectMode,
  obGoStep,
  obNextStep,
  obPrevStep,
  obSelectTheme,
  obSelectLang,
  obSelectProvider,
  obSyncHybridUI,
  obSelectNetMode,
  obApplyDetectedOllama,
  obOnCompatPresetChange,
  obMarkProxyTouched,
  obMarkNetTouched,
  obApplyProxyPreset,
  obApplySmartDnsPreset,
  obSelectAudioMode,
  obSyncSttProviderUI,
  obSyncTtsEngineUI,
  obToggleMicProbe,
  obTestKey,
  obGreetTest,
  obStartVp,
  obStepVp,
  obFinishVp,
  obCancelVp,
  obPreviewProfile,
  obOpenExtensionFolder,
  obCopyExtPath,
  obFinish,
  obFinishAndTry,
});

window.__FRIDAY_PANEL_READY__ = true;
try { sessionStorage.removeItem('friday_boot_retry'); } catch (_e) {}

// Card ambient glow follow cursor (throttled via requestAnimationFrame)
let _glowRaf = 0;
document.addEventListener('mousemove', (ev) => {
  const card = ev.target.closest?.('.card');
  if (!card || _glowRaf) return;
  const cx = ev.clientX;
  const cy = ev.clientY;
  _glowRaf = requestAnimationFrame(() => {
    _glowRaf = 0;
    const r = card.getBoundingClientRect();
    card.style.setProperty('--mx', (cx - r.left) + 'px');
    card.style.setProperty('--my', (cy - r.top) + 'px');
  });
});

// Global hotkeys: Ctrl+S save, Ctrl+K palette, Ctrl+B sidebar, 1..9 tab switch
document.addEventListener('keydown', (ev) => {
  if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 's') {
    ev.preventDefault();
    saveSettings();
    return;
  }
  if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'k') {
    ev.preventDefault();
    openCommandPalette();
    return;
  }
  if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'b') {
    ev.preventDefault();
    toggleSidebar();
    return;
  }
  if (ev.key === 'Escape') {
    closeCommandPalette();
    closeSidebar();
  }
  const tag = (document.activeElement?.tagName || '').toLowerCase();
  if (tag === 'input' || tag === 'textarea' || tag === 'select' || ev.ctrlKey || ev.metaKey || ev.altKey) return;
  const tabKeys = {
    '1': 'live',
    '2': 'voice',
    '3': 'brain',
    '4': 'telegram',
    '5': 'apps',
    '6': 'health',
  };
  if (tabKeys[ev.key]) showTab(tabKeys[ev.key]);
});

// Dirty indicator scoped strictly to settings forms across Voice, Brain Models, Apps, Autostart & Telegram
const _DIRTY_SCOPE_SEL = '#tab-voice,#brainModelsPane,#cardPcTools,#cardAutostart,#tab-telegram';
const _TRANSIENT_SEL = '#keysList,#new_pool_key,#ayuVipAddInput,#ayuCameoAddInput,#ayu_qr_label,#ayu_qr_pwd,#tg_call_qr_pwd,#imap_email,#imap_pass,#imap_host,#imap_port,#tg_mission_contact,#tg_mission_text';
function _sectionForTarget(el) {
  if (el.closest?.('#cardPcTools,#cardAutostart')) return 'apps';
  if (el.closest?.('#tab-telegram')) return 'telegram';
  return 'settings';
}
document.addEventListener('input', (ev) => {
  if (ev.target.closest?.(_DIRTY_SCOPE_SEL) && !ev.target.closest?.(_TRANSIENT_SEL)) {
    setDirty(true, _sectionForTarget(ev.target));
  }
});
document.addEventListener('change', (ev) => {
  if (ev.target.closest?.(_DIRTY_SCOPE_SEL) && !ev.target.closest?.(_TRANSIENT_SEL)) {
    setDirty(true, _sectionForTarget(ev.target));
  }
});
onAppearanceDirty((dirty) => setDirty(dirty, 'appearance'));

// Wire state listeners
onStateLoaded(applyVoiceState);
onStateLoaded(applyBrainState);
onStateLoaded(applyMemoryState);
onStateLoaded(applyUserProfileState);
onStateLoaded(applyTelegramState);
onStateLoaded(applyAppsState);
onStateLoaded(applyPluginsState);
onStateLoaded(syncAppearanceFromState);
onStateLoaded(applyOnboardingState);
onStateLoaded(() => refreshEmptyChatStarters());

function _syncAppsSubTabLoad(sub) {
  if (sub === 'mcp') {
    loadInstalledMcp();
    if (!isMcpStoreLoaded()) searchMcpStore();
  } else if (sub === 'plugins') {
    loadPlugins();
  }
}

function _syncHealthSubTabLoad(sub) {
  if (sub === 'services') loadHealth();
  else if (sub === 'xray') loadLatencyInspector();
}

// Wire tab and sub-tab activation hooks
onTabChange((name) => {
  if (name === 'live') {
    resetLiveUnread();
    scrollFeedBottom(true);
    pollFeed();
  } else if (name === 'apps') {
    _syncAppsSubTabLoad(getActiveSubTab('apps'));
  } else if (name === 'health') {
    _syncHealthSubTabLoad(getActiveSubTab('health'));
  }
});

onSubTabChange((group, name) => {
  if (group === 'apps' && getActiveTab() === 'apps') {
    _syncAppsSubTabLoad(name);
  } else if (group === 'health' && getActiveTab() === 'health') {
    _syncHealthSubTabLoad(name);
  }
});

initAppearance();
initI18n();
onLanguageChanged(() => loadState());
initChatComposer();
initVoiceHotkeys();
initNavigation();
loadState();
if ($('vpLiveBox')) pollVp();
pollFeed();

async function _refreshBridgeIndicators() {
  if (document.visibilityState === 'hidden') return;
  try {
    const d = await apiGet('/api/health?limit=1');
    if (d && d.ok) syncHealthServicesToIndicators(d.services || []);
  } catch (_e) {}
}
setTimeout(_refreshBridgeIndicators, 3500);
setInterval(_refreshBridgeIndicators, 15000);
