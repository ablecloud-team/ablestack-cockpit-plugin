export const VM_CPU_OPTIONS = [8, 16, 32].map((value) => ({
  value: String(value),
  label: `${value} vCore`,
}));

export const VM_MEMORY_OPTIONS = [16, 32, 64].map((value) => ({
  value: String(value),
  label: `${value} GiB`,
}));
