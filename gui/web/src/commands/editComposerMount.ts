let mounted = 0;

export function registerEditComposer(): () => void {
  mounted += 1;
  return () => {
    mounted -= 1;
  };
}

export function editComposerMounted(): boolean {
  return mounted > 0;
}
