// SPDX-License-Identifier: MIT
import js from "@eslint/js";
import tseslint from "typescript-eslint";
export default tseslint.config(
  { ignores: ["build/**", ".react-router/**", "node_modules/**"] },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  // One Intl formatter holds about 30 KB that the garbage collector does not count. Made inside a function it is made per
  // call, and thousands pile up before one is released (app/lib/format.ts), so a formatter is a constant of its module.
  { files: ["app/**/*.{ts,tsx}"], rules: { "no-restricted-syntax": ["error", { selector: ":matches(FunctionDeclaration, MethodDefinition, VariableDeclarator > :function) NewExpression[callee.object.name='Intl']", message: "Make the formatter once, as a constant of the module." }] } },
  { files: ["**/*.mjs"], languageOptions: { globals: { process: "readonly", URL: "readonly", structuredClone: "readonly", Buffer: "readonly" } }, rules: { "no-unused-vars": ["error", { argsIgnorePattern: "^_" }], "@typescript-eslint/no-unused-vars": ["error", { argsIgnorePattern: "^_" }] } },
);
