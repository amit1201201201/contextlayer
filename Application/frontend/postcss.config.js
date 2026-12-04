/**
 * `postcss-import` FIRST, and it is not optional here.
 *
 * Vite hands every `.css` file to PostCSS as its own root, and Tailwind
 * refuses a root that contains `@layer base` without a matching
 * `@tailwind base` in the same root. With three products sharing one design
 * system that leaves two bad options: repeat the three `@tailwind` directives
 * in every stylesheet (which emits the entire utility layer three times into
 * one bundle, and the last copy then wins every specificity tie), or inline
 * the stylesheets into one root before Tailwind sees them.
 *
 * This is the second. Each app has ONE entry stylesheet that `@import`s the
 * shared system and its own layers; postcss-import flattens them, and Tailwind
 * gets exactly one root with exactly one set of directives.
 */
export default {
  plugins: {
    'postcss-import': {},
    tailwindcss: {},
    autoprefixer: {},
  },
}
