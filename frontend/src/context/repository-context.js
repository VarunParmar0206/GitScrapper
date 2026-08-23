import { createContext, useContext } from "react";

// The context object and its consumer hook live in a non-component module
// so fast refresh can treat RepositoryContext.jsx as a components-only file.
const RepositoryContext = createContext(null);

export const useRepository = () => useContext(RepositoryContext);

export default RepositoryContext;
