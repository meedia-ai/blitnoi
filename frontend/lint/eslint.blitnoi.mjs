// Blitnoï's ESLint layer over Streamlit's own configuration, for the files
// the session-frontend patches create (scripts/lint-frontend.py
// copies it into the prepared tree and gives it those files only). The
// lines the patches change in Streamlit's files hold to Streamlit's rules.
// The rules' type information is that of the workspaces' tsconfig.blitnoi.json,
// which the script writes with the checks Streamlit's tsconfig leaves off:
// the guards those checks require are not unnecessary to these rules.

import tseslint from "typescript-eslint"

const WORKSPACES = ["lib", "connection", "app"]

import streamlit from "./eslint.config.mjs"

export default [
  ...streamlit,
  ...tseslint.configs.strictTypeChecked.map(config => ({
    ...config,
    files: ["**/*.{ts,tsx,js,mjs}"],
  })),
  ...tseslint.configs.stylisticTypeChecked.map(config => ({
    ...config,
    files: ["**/*.{ts,tsx,js,mjs}"],
  })),
  {
    files: ["**/*.{ts,tsx,js,mjs}"],
    languageOptions: {
      parserOptions: {
        projectService: false,
        project: WORKSPACES.map(name => `./${name}/tsconfig.blitnoi.json`),
        tsconfigRootDir: import.meta.dirname,
      },
    },
    rules: {
      // Numbers and booleans in template strings read as what they are.
      "@typescript-eslint/restrict-template-expressions": [
        "error",
        { allowNumber: true, allowBoolean: true },
      ],
    },
  },
]
