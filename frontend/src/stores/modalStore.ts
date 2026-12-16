import { defineStore } from 'pinia';
import type { RunSource } from '@/components/Account/bots/runDraft';
import { ref, shallowRef } from 'vue';

export const useModalStore = defineStore('modal', () => {
  const activeModal = ref<string | null>(null);

  const botRun = shallowRef<RunSource>();

  function openModal(name: string, source?: RunSource): void {
    botRun.value = source;
    activeModal.value = name;
  }

  function closeModal(): void {
    botRun.value = undefined;
    activeModal.value = null;
  }

  function isModalOpen(name: string): boolean {
    return activeModal.value === name;
  }

  return {
    activeModal,
    botRun,
    openModal,
    closeModal,
    isModalOpen,
  };
});
