// ESLint for the JavaScript Blitnoï ships outside the Streamlit frontend: the
// page shim, Service Worker and Pyodide worker of `blitnoi pack`, the
// components of bn.ext (annotator, grid, 3D viewer) and the Node runtimes the
// tests drive. scripts/lint-frontend.py copies it into the prepared tree, for
// its node_modules, and runs it from the repository's root.

import js from "@eslint/js"
import globals from "globals"

const strict = {
  ...js.configs.recommended.rules,
  // Comparisons and conversions say what they mean.
  eqeqeq: ["error", "always"],
  "no-implicit-coercion": "error",
  radix: "error",
  // Bindings: one meaning per name, constant unless reassigned.
  "no-var": "error",
  "prefer-const": "error",
  "no-shadow": ["error", { builtinGlobals: false, hoist: "functions" }],
  // A closure may name what its scope defines after it, and is called later.
  "no-use-before-define": [
    "error",
    { functions: false, classes: true, variables: false },
  ],
  "no-param-reassign": "error",
  // What a rest pattern leaves out is named to be left out.
  "no-unused-vars": [
    "error",
    { args: "after-used", caughtErrors: "none", ignoreRestSiblings: true },
  ],
  // Control flow.
  curly: ["error", "multi-line"],
  "consistent-return": "error",
  "default-case-last": "error",
  "no-else-return": ["error", { allowElseIf: false }],
  "no-lonely-if": "error",
  "no-useless-return": "error",
  "no-unneeded-ternary": "error",
  "no-throw-literal": "error",
  "prefer-promise-reject-errors": "error",
  "no-promise-executor-return": "error",
  "no-await-in-loop": "off",
  "require-atomic-updates": "off",
  // Leftovers and dangerous forms.
  "no-console": ["error", { allow: ["error", "warn"] }],
  "no-eval": "error",
  "no-implied-eval": "error",
  "no-new-func": "error",
  "no-new-wrappers": "error",
  "no-proto": "error",
  "no-return-assign": "error",
  "no-self-compare": "error",
  "no-sequences": "error",
  "no-template-curly-in-string": "error",
  "no-unmodified-loop-condition": "error",
  "no-unreachable-loop": "error",
  "no-useless-concat": "error",
  "no-useless-rename": "error",
  "object-shorthand": "error",
  "prefer-template": "off",
  "prefer-rest-params": "error",
  "prefer-spread": "error",
  "prefer-object-has-own": "error",
  "no-constructor-return": "error",
  "no-duplicate-imports": "error",
  "no-self-assign": "error",
  "array-callback-return": "error",
  "no-loop-func": "error",
}

export default [
  {
    files: ["python/blitnoi/**/*.js", "tests/*.mjs"],
    linterOptions: { reportUnusedDisableDirectives: "error" },
    rules: strict,
  },
  {
    // The page's shim: a classic script before Streamlit's frontend, whose
    // top-level names would land on the page's window.
    files: ["python/blitnoi/_browser_assets/shim.js"],
    languageOptions: { sourceType: "script", globals: globals.browser },
    rules: { "no-implicit-globals": "error" },
  },
  {
    // The Service Worker, a classic script with a global scope of its own.
    files: ["python/blitnoi/_browser_assets/sw.js"],
    languageOptions: { sourceType: "script", globals: globals.serviceworker },
  },
  {
    // The Pyodide worker, a module worker.
    files: ["python/blitnoi/_browser_assets/worker.js"],
    languageOptions: { sourceType: "module", globals: globals.worker },
  },
  {
    // Components v2 modules, which run in the page.
    files: ["python/blitnoi/ext/**/*.js"],
    languageOptions: { sourceType: "module", globals: globals.browser },
  },
  {
    // The Node runtimes the tests drive, which say on standard output that
    // they passed.
    files: ["tests/*.mjs"],
    languageOptions: { sourceType: "module", globals: globals.node },
    rules: { "no-console": "off" },
  },
]
