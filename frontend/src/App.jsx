import { Route, Routes } from "react-router-dom";
import { EmptyState, Page, SecondaryLink } from "./components/ui";
import Generating from "./pages/Generating";
import Group from "./pages/Group";
import Itinerary, { DemoItinerary, SharedItinerary } from "./pages/Itinerary";
import JoinGroup from "./pages/JoinGroup";
import NewGroup from "./pages/NewGroup";
import MyTrips from "./pages/MyTrips";
import NewTrip from "./pages/NewTrip";

function NotFound() {
  return (
    <Page>
      <EmptyState
        title="Page not found"
        message="That address does not exist."
        action={<SecondaryLink to="/">Plan a trip</SecondaryLink>}
      />
    </Page>
  );
}

export default function App() {
  return (
    <Routes>
      <Route path="/" element={<NewTrip />} />
      <Route path="/my-trips" element={<MyTrips />} />
      <Route path="/groups/new" element={<NewGroup />} />
      <Route path="/groups/:id" element={<Group />} />
      <Route path="/join/:token" element={<JoinGroup />} />
      <Route path="/trips/:id/generating" element={<Generating />} />
      <Route path="/trips/:id" element={<Itinerary />} />
      <Route path="/demo/:slug" element={<DemoItinerary />} />
      <Route path="/s/:shareId" element={<SharedItinerary />} />
      <Route path="*" element={<NotFound />} />
    </Routes>
  );
}
