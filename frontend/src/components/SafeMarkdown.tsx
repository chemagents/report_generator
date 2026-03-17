import ReactMarkdown from "react-markdown";
import rehypeRaw from "rehype-raw";
import rehypeSanitize, { defaultSchema } from "rehype-sanitize";


const safeSchema = {
  ...defaultSchema,
  tagNames: [...(defaultSchema.tagNames || []), "sub", "sup", "br"],
  attributes: {
    ...(defaultSchema.attributes || {}),
    sub: [],
    sup: [],
    br: [],
  },
};


interface SafeMarkdownProps {
  children: string;
}


export default function SafeMarkdown({ children }: SafeMarkdownProps) {
  return <ReactMarkdown rehypePlugins={[rehypeRaw, [rehypeSanitize, safeSchema]]}>{children}</ReactMarkdown>;
}
