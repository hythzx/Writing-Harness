<script setup lang="ts">
import { ref, onMounted, onBeforeUnmount, watch } from "vue";
import { EditorView, placeholder } from "@codemirror/view";
import { markdown } from "@codemirror/lang-markdown";
import { minimalSetup } from "codemirror";
const props = defineProps<{
  modelValue: string;
  label: string;
  locked: boolean;
  hint: string;
}>();
const emit = defineEmits(["update:modelValue"]);
const host = ref<HTMLElement>();
let editor: EditorView;
onMounted(
  () =>
    (editor = new EditorView({
      parent: host.value,
      doc: props.modelValue,
      extensions: [
        minimalSetup,
        EditorView.editable.of(!props.locked),
        markdown(),
        placeholder(props.hint),
        EditorView.lineWrapping,
        EditorView.contentAttributes.of({ "aria-label": props.label }),
        EditorView.updateListener.of((u) => {
          if (u.docChanged) emit("update:modelValue", u.state.doc.toString());
        }),
      ],
    })),
);
watch(
  () => props.modelValue,
  (v) => {
    if (editor && v !== editor.state.doc.toString())
      editor.dispatch({
        changes: { from: 0, to: editor.state.doc.length, insert: v },
      });
  },
);
onBeforeUnmount(() => editor.destroy());
</script>
<template><div ref="host" class="editor" /></template>
