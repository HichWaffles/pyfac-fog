/** PYFAC 12's palette as CSS variables (src/styles.css), plus Tailwind's blue/cyan/sky scales it uses. */
export default {
  content: ["./pages/*.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: "var(--ink)",
        deep: "var(--deep)",
        muted: "var(--muted)",
        faint: "var(--faint)",
        line: "var(--line)",
        ok: "var(--ok)",
        warn: "var(--warn)",
        bad: "var(--bad)",
        run: "var(--run)",
        idle: "var(--idle)",
      },
      fontFamily: {
        sans: ['"Plus Jakarta Sans"', "system-ui", "sans-serif"],
        display: ['"Space Grotesk"', "system-ui", "sans-serif"],
        mono: ["ui-monospace", "SFMono-Regular", "Consolas", "monospace"],
      },
    },
  },
  plugins: [],
};
